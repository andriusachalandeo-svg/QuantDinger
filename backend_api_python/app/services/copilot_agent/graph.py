"""One finite LangGraph step per dispatch, with durable application checkpoints.

Waiting on a backtest or specialist inference releases the AI worker. PostgreSQL
owns state between invocations; ambiguous billable calls are never repeated.
"""
import time
from typing import TypedDict
from langgraph.graph import StateGraph, END

from app.services.agent_council import build_agent_plan, consolidate_findings


class Envelope(TypedDict):
    state: dict


class Cancelled(Exception):
    pass


class ResearchGraph:
    def __init__(self, skills, checkpoint, check_cancelled):
        self.skills, self.checkpoint, self.check_cancelled = skills, checkpoint, check_cancelled
        graph = StateGraph(Envelope)
        for name in ('analyze', 'council', 'submit', 'wait', 'compare'):
            graph.add_node(name, getattr(self, name))
            graph.add_edge(name, END)
        graph.set_conditional_entry_point(lambda envelope: envelope['state']['phase'])
        self.graph = graph.compile()

    def persist(self, state, **changes):
        if self.check_cancelled():
            raise Cancelled()
        state.update(changes)
        if not self.checkpoint(state):
            raise Cancelled()
        return {'state': state}

    def run(self, state):
        if self.check_cancelled():
            raise Cancelled()
        if state['version'] != 1:
            return self.persist(state, status='attention', error='researchTask.versionChanged')
        if time.time() >= state['deadline']:
            self.skills.cancel(state)
            return self.persist(state, status='failed', error='researchTask.timeout')
        return self.graph.invoke({'state': dict(state)}, config={'recursion_limit': 4})

    def infer(self, state, compare):
        phase = 'compare' if compare else 'analyze'
        if state.get('inference_started'):
            return self.persist(state, status='attention', error='researchTask.interrupted')
        events = state['events'] + [{'skill': 'backtest.compare' if compare else 'backtest.analyze', 'at': time.time()}]
        self.persist(state, status='running', inference_started=phase, events=events)
        report = self.skills.analyze(state, compare=compare)
        answer = (report.get('conversation') or [{}])[-1]
        changes = {'inference_started': None, 'final_report' if compare else 'report': report}
        if answer.get('status') != 'ok' or not report.get('history_saved'):
            return self.persist(state, **changes, status='attention',
                                error=answer.get('error_code') or 'researchTask.analysisFailed')
        if compare:
            return self.persist(state, **changes, status='completed')

        council_plan = build_agent_plan({
            'objective': state['request']['goal'],
            'market': state['request'].get('market', 'unspecified'),
            'symbol': state['request'].get('symbol', 'unspecified'),
        })
        changes.update({
            'agent_council': {'status': 'queued', 'plan': council_plan, 'findings': [],
                              'execution_enabled': False, 'execution_authorized': False,
                              'requires_human_approval': True},
            'council_cursor': 0,
            'council_call_started': False,
            'phase': 'council',
            'events': state['events'] + [{'skill': 'agent_council.dispatch',
                'at': time.time(), 'agent_count': council_plan['agent_count'], 'status': 'queued'}],
        })
        return self.persist(state, **changes, status='running')

    def analyze(self, envelope):
        return self.infer(envelope['state'], False)

    def council(self, envelope):
        state = envelope['state']
        council = state.get('agent_council') or {}
        plan = council.get('plan') or {}
        assignments = plan.get('assignments') or []
        cursor = state.get('council_cursor', 0)
        if len(assignments) != 40 or not 0 <= cursor <= 40:
            return self.persist(state, status='attention', error='agentCouncil.invalidPlan')
        if state.get('council_call_started'):
            return self.persist(state, status='attention', error='agentCouncil.interrupted')
        if cursor == 40:
            result = consolidate_findings(plan.get('task') or {}, council.get('findings') or [])
            council.update(status='completed_review_only', result=result,
                           execution_enabled=False, execution_authorized=False,
                           requires_human_approval=True)
            proposals = ((state.get('report') or {}).get('conversation') or [{}])[-1].get('experiments') or []
            if state['request'].get('validate') and proposals:
                return self.persist(state, agent_council=council, phase='submit',
                                    proposal=proposals[0], report_id=state['report']['history_id'],
                                    status='running')
            return self.persist(state, agent_council=council, status='completed',
                                outcome='agent_council_review_only')

        assignment = assignments[cursor]
        self.persist(state, status='running', council_call_started=True,
                     agent_council={**council, 'status': 'running'})
        finding = self.skills.run_agent(state, assignment)
        findings = list(council.get('findings') or [])
        findings.append(finding)
        events = state['events'] + [{'skill': 'agent_council.agent', 'at': time.time(),
                                     'agent_id': assignment['agent_id'], 'completed': cursor + 1}]
        return self.persist(state, council_call_started=False, council_cursor=cursor + 1,
                            agent_council={**council, 'status': 'running', 'findings': findings},
                            events=events)

    def compare(self, envelope):
        return self.infer(envelope['state'], True)

    def submit(self, envelope):
        state = envelope['state']
        self.persist(state, status='running')
        job_id = self.skills.submit(state)
        state['job_id'] = job_id
        try:
            return self.persist(state, phase='wait', status='waiting', events=state['events'] + [
                {'skill': 'strategy.validate_parameters', 'at': time.time(), 'job_id': job_id}])
        except Cancelled:
            self.skills.cancel(state)
            raise

    def wait(self, envelope):
        state = envelope['state']
        job = self.skills.poll(state)
        if not job or job['status'] in ('failed', 'cancelled'):
            return self.persist(state, status='failed', error='researchTask.experimentFailed')
        if job['status'] != 'succeeded':
            return self.persist(state, status='waiting', progress=job.get('progress'))
        result = job.get('result') or {}
        if result.get('kind') != 'backtest_research' or result.get('originalRunId') != state['request']['run_id']:
            return self.persist(state, status='failed', error='researchTask.experimentFailed')
        return self.persist(state, status='running', phase='compare', result=result)
