from dataclasses import replace
import json

from tenderloom.amendment_chain.amendment_chain_rules import (
    check, settings, superseded_labels,
)
from tenderloom.amendment_chain.service import assess, validate
from tenderloom.notice_freshness.contracts import Cohort
from tenderloom.model import Candidate, Request
from tests.fixture import Base, DATA, QUERY


CONDITIONS = json.loads((DATA/'operator_checks.json').read_text())


class TestOperations(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        row = self.snapshot.rows['first']
        self.first = Candidate('first', row, 1)

    def operation(self, options='accept', entries=None):
        query = Request.parse(QUERY)
        query = replace(query, facets=query.facets | CONDITIONS[options])
        return assess(self.snapshot, query, [self.first] if entries is None else entries, Cohort())

    def test_published_reference_check_yields_witness(self):
        accepted, filtered = self.operation()
        self.assertEqual(filtered,{})
        self.assertEqual(len(accepted),1)
        evidence = [line for line in accepted[0].evidence if line['type']=='operator_check']
        self.assertEqual(len(evidence),1)
        self.assertIn(CONDITIONS['evidence'], evidence[0])

    def test_structured_conflict_excludes_candidate(self):
        accepted, filtered = self.operation('deny')
        self.assertEqual(accepted,[])
        self.assertEqual(filtered,{CONDITIONS['reason']:1})

    def test_repeat_after_process_restart_keeps_business_result(self):
        direct = self.operation()
        self.snapshot = self.restart().catalog.read()
        self.assertEqual(self.operation(), direct)

    def test_empty_operator_batch_is_neutral(self):
        self.assertEqual(self.operation(entries=[]),([],{}))

    def test_operator_check_does_not_mutate_original(self):
        evaluation, _ = self.operation()
        self.assertEqual(self.first.evidence, ())
        self.assertTrue(evaluation[0].evidence)
        self.assertEqual(evaluation[0].row,self.first.row)

    def test_declared_operation_coexists_with_empty_policy(self):
        self.assertIsNotNone(validate({}))
        self.assertIsNotNone(validate(self.snapshot.policy))


class TestSupersession(Base):
    """旧补遗在存在生效替代补遗时停办失效，即使新文尚未公开或入库。"""

    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.registry = settings(self.snapshot.policy['operation'])
        self.row = self.snapshot.rows['first']

    def request_for(self, lot):
        query = Request.parse(QUERY)
        return replace(query, facets=query.facets | {'lot': lot, 'topic': 'colour'})

    def test_effective_replacement_retires_old_addendum_for_its_lot(self):
        # photo-light (issued 11900) replaces thread-approval for loom-a and is
        # already effective at the request clock 12000.
        retired = superseded_labels(self.registry, 'loom-a', 12000)
        self.assertEqual(retired, frozenset({'thread-approval'}))
        verdict = check(self.row, self.request_for('loom-a'), self.registry, None)
        self.assertEqual(verdict.denial, 'ADDENDUM_SUPERSEDED')

    def test_lot_specific_replacement_does_not_retire_addendum_elsewhere(self):
        # loom-b is outside photo-light's lot list, so thread-approval stays live.
        self.assertNotIn('thread-approval', superseded_labels(self.registry, 'loom-b', 12000))
        verdict = check(self.row, self.request_for('loom-b'), self.registry, None)
        self.assertEqual(verdict.denial, '')

    def test_replacement_not_yet_issued_keeps_old_addendum_live(self):
        # Before the replacement's issue time, nothing is superseded and the
        # incumbent addendum remains the live head.
        self.assertEqual(superseded_labels(self.registry, 'loom-a', 11850), frozenset())
        request = replace(self.request_for('loom-a'), at=11850)
        verdict = check(self.row, request, self.registry, None)
        self.assertEqual(verdict.denial, '')
        self.assertEqual(verdict.details['amendment'], 'thread-approval')

    def test_pending_publication_of_replacement_still_blocks_old_addendum(self):
        # The new text need not carry a publication seal nor exist in the
        # catalog: registry-level effectiveness alone suspends the old addendum.
        row_without_seal = dict(self.row, attributes=dict(self.row['attributes']))
        verdict = check(row_without_seal, self.request_for('loom-a'), self.registry, None)
        self.assertEqual(verdict.denial, 'ADDENDUM_SUPERSEDED')

    def test_superseded_candidate_never_reaches_scored_results(self):
        request = self.request_for('loom-a')
        checked, declined = assess(self.snapshot, request, [Candidate('first', self.row, 1)], Cohort())
        self.assertEqual(checked, [])
        self.assertEqual(declined, {'ADDENDUM_SUPERSEDED': 1})


class TestBaseDocumentIsolation(Base):
    """无补遗标记的基础文档必须接受同等的国别、资格与主题隔离审查。"""

    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.registry = settings(self.snapshot.policy['operation'])
        self.base_row = self.snapshot.rows['backup']
        self.assertNotIn('amendment', self.base_row['attributes'])

    def assess_base(self, attributes, facets=None):
        row = dict(self.base_row, attributes=attributes)
        query = replace(Request.parse(QUERY), facets=facets or {})
        return check(row, query, self.registry, None)

    def test_unrestricted_base_document_passes(self):
        verdict = self.assess_base({})
        self.assertEqual(verdict.denial, '')
        self.assertEqual(verdict.details, {'disclosure': 'published_base_terms'})

    def test_territory_restriction_is_enforced_on_base_document(self):
        restricted = {'eligible_countries': ['abroad']}
        verdict = self.assess_base(restricted, {'country': 'domestic'})
        self.assertEqual(verdict.denial, 'BID_TERRITORY_DIFFERENT')
        self.assertEqual(self.assess_base(restricted, {'country': 'abroad'}).denial, '')

    def test_prequalification_is_enforced_on_base_document(self):
        gated = {'prequalification': True}
        self.assertEqual(self.assess_base(gated, {}).denial, 'PREQUALIFICATION_REQUIRED')
        self.assertEqual(self.assess_base(gated, {'topic': 'colour'}).denial, 'PREQUALIFICATION_REQUIRED')
        query = replace(Request.parse(QUERY), roles=('prequalified',))
        verdict = check(dict(self.base_row, attributes=gated), query, self.registry, None)
        self.assertEqual(verdict.denial, '')

    def test_topic_contract_is_enforced_on_base_document(self):
        scoped = {'question_contract': 'colour'}
        self.assertEqual(self.assess_base(scoped, {'topic': 'colour'}).denial, '')
        self.assertEqual(self.assess_base(scoped, {'topic': 'delivery'}).denial, 'QUESTION_SCOPE_MISMATCH')
