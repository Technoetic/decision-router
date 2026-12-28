"""Joint receipt controls with synthetic rows, no remote call or actual host settings."""
import copy
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from decision_router import certificate_audit as audit, certify, providers

PLAN = {"alpha": "0.1", "delta": "0.1", "max_escalation": "0.2", "planned_runs": 1,
        "grid": [0.99, 0.9, 0.5], "model": None}
ROWS = [[0.995, True]] * 100


class JointAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        config = self.write('config.json', {})
        self._patch_config(config)
        p = patch.object(providers, '_exchange', side_effect=AssertionError('no network'))
        p.start(); self.addCleanup(p.stop)
        self.report = certify.certify_multi_risk(ROWS, alpha=.1, delta=.1, max_escalation=.2,
                                                 grid=PLAN['grid'], protocol=certify.protocol_for())

    def _patch_config(self, config):
        p = patch.dict(os.environ, {"DR_CONFIG": config, "DR_STATE_DIR": str(self.path / 'state')})
        p.start(); self.addCleanup(p.stop)

    def write(self, name, data):
        path = self.path / name
        path.write_text(json.dumps(data), encoding='utf-8')
        return str(path)

    def run_cli(self, args):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = audit.main(args)
        return code, json.loads(stdout.getvalue())

    def bind(self, **kwargs):
        return audit.audit(ROWS, PLAN, report=self.report, **kwargs)

    def test_bind_and_recheck_without_search(self):
        with patch.object(certify.calibration, 'certify_threshold', side_effect=AssertionError('no search')):
            issued = self.bind()
            self.assertTrue(issued['holds'])
            self.assertEqual(issued['scope']['evidence_binding'], 'created')
            self.assertEqual(issued['scope']['sample_separation']['status'], 'not_verified')
            self.assertEqual(issued['scope']['sampling_independence'], 'not_verified')
            verdict = audit.audit(ROWS, PLAN, receipt=issued['receipt'])
            self.assertTrue(verdict['holds'])
            self.assertEqual(verdict['scope']['evidence_binding'], 'checked')
            self.assertEqual(verdict['threshold'], .5)

    def test_changed_joint_claim_is_not_an_error_only_success(self):
        for key, value in [('max_escalation', .00001), ('delta_escalation','0.2'), ('planned_runs',2),
                           ('escalated',False), ('escalation_certified_count',0), ('feasible_thresholds',[.99]),
                           ('escalation_walk_stopped_at',{}), ('certified_both',1)]:
            with self.subTest(key=key):
                r = copy.deepcopy(self.report); r['multi_risk'][key] = value
                result = audit.audit(ROWS, PLAN, report=r)
                self.assertFalse(result['holds']); self.assertNotIn('receipt', result)

    def test_context_hash_mutations(self):
        for field in ('spec_sha256', 'protocol', 'stopped_at'):
            r = copy.deepcopy(self.report); r['certificate'][field] = '0'*64
            self.assertFalse(audit.audit(ROWS, PLAN, report=r)['holds'])

    def test_same_grid_counts_are_not_same_input(self):
        receipt = self.bind()['receipt']
        r = audit.audit([[.999, True]]*100, PLAN, receipt=receipt)
        self.assertFalse(r['holds']); self.assertEqual(r['scope']['joint_arithmetic'], 'checked')
        self.assertEqual(r['scope']['evidence_binding'], 'mismatch')
        self.assertEqual(r['scope']['evidence_fields']['rows_sha256'], 'mismatch')
        self.assertTrue(audit.audit([{'score':.995,'correct':1}]*100, PLAN, receipt=receipt)['holds'])

    def test_expected_plan_and_actual_protocol(self):
        receipt = self.bind()['receipt']
        self.assertFalse(audit.audit(ROWS, dict(PLAN, max_escalation='0.3'), receipt=receipt)['holds'])
        changed = dict(certify.protocol_for(), question_templates_sha256='0'*64)
        with patch.object(certify, 'protocol_for', return_value=changed):
            self.assertFalse(audit.audit(ROWS, PLAN, receipt=receipt)['holds'])

    def test_no_joint_threshold(self):
        result = audit.audit(ROWS, dict(PLAN, max_escalation='0.00001'), report=self.report)
        self.assertEqual(result['scope']['joint_arithmetic'],'no_joint_certificate')
        self.assertFalse(result['holds'])

    def test_walks_stopping_at_distinct_steps(self):
        rows = [[.99, True]]*90 + [[.5, False]]*10
        plan = dict(PLAN, max_escalation='0.3', grid=[.99,.9,.5])
        raw = certify.certify_multi_risk(rows, alpha=.1, delta=.1, max_escalation=.3, grid=plan['grid'],
                                        protocol=certify.protocol_for())
        issued = audit.audit(rows, plan, report=raw)
        self.assertTrue(issued['holds'])
        self.assertEqual(issued['threshold'],.9)
        self.assertEqual(issued['receipt']['claim']['certificate']['stopped_at']['step'],.5)

    def test_escalation_stop_and_planned_runs(self):
        rows = [[.995, True]] * 80 + [[.8, True]] * 20
        plan = dict(PLAN, max_escalation='0.1', planned_runs=3, grid=[.99,.9,.5])
        raw = certify.certify_multi_risk(rows, alpha=.1, delta=.1, max_escalation=.1,
                                        planned_runs=3, grid=plan['grid'], protocol=certify.protocol_for())
        result = audit.audit(rows,plan,report=raw)
        self.assertTrue(result['holds']); self.assertEqual(result['walks']['escalation_steps'],1)
        self.assertEqual(result['receipt']['claim']['multi_risk']['escalation_walk_stopped_at']['step'],.9)
        self.assertFalse(audit.audit(rows,dict(plan,planned_runs=1),receipt=result['receipt'])['holds'])

    def test_case_id_overlap_and_scope(self):
        fit = [f'fit-{i}' for i in range(100)]
        fresh = [f'fresh-{i}' for i in range(100)]
        manifest = {'namespace':'local', 'fit_cases': fit, 'certification_cases': fresh}
        issued = self.bind(manifest=manifest)
        self.assertTrue(issued['holds']); self.assertEqual(issued['scope']['sample_separation']['overlap'],0)
        reused = dict(manifest, certification_cases=fit[-30:]+fresh[:70])
        result = self.bind(manifest=reused)
        self.assertFalse(result['holds']); self.assertEqual(result['scope']['sample_separation']['overlap'],30)
        self.assertNotIn('fit-99',json.dumps(result)); self.assertNotIn('receipt',result)
        self.assertFalse(audit.audit(ROWS, PLAN, receipt=issued['receipt'])['holds'])
        self.assertTrue(audit.audit(ROWS, PLAN, receipt=issued['receipt'],manifest=manifest)['holds'])

    def test_cli_exit_contract_and_strict_json(self):
        rows = self.write('rows.json', ROWS); plan = self.write('plan.json', PLAN)
        report = self.write('report.json', self.report)
        code, result = self.run_cli([rows,plan,'--bind',report]); self.assertEqual(code,0)
        receipt = self.write('receipt.json', result)
        self.assertEqual(self.run_cli([rows,plan,'--check',receipt])[0],0)
        result['receipt']['evidence']['rows_sha256']='bad'; self.write('receipt.json',result)
        self.assertEqual(self.run_cli([rows,plan,'--check',receipt])[0],1)
        Path(plan).write_text('{"alpha":"0.1","alpha":"0.2"}',encoding='utf-8')
        self.assertEqual(self.run_cli([rows,plan,'--bind',report])[0],2)

    def test_malformed_plan_rows_manifest(self):
        for invalid in (dict(PLAN,planned_runs=True),dict(PLAN,grid=[.5,.9]),dict(PLAN,delta='0.5'),dict(PLAN,alpha='0.10000000000000001')):
            with self.assertRaises(ValueError): audit.audit(ROWS,invalid,report=self.report)
        for invalid in ([[True,True]], [[.5,2]], [[float('nan'),True]]):
            with self.assertRaises(ValueError): audit.audit(invalid,PLAN,report=self.report)
        with self.assertRaises(ValueError): self.bind(manifest={'namespace':'local','fit_cases':['x','x'],'certification_cases':['y']*100})

if __name__ == '__main__':
    unittest.main()
