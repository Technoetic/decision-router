"""v0.21.0: doctor reports broken text, names what the hook ignores, and prints no pasted token.

Every "is reported" case sits next to the same settings without the cause, so that a check that is
degraded for another reason cannot pass for this one.
"""

import contextlib
import dataclasses
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from decision_router import calibration, catalog, doctor, evaluate, evidence, providers, router
from decision_router.providers import DECISION_MODELS, GEMINI, JEV, PPLX, WIZ
from tests.test_v0200_settings_keys import OfflineClient, _every_setting


HALF = "Find an order \ud83d"  # the first half of an emoji, as left by text that was cut by length
WHOLE = "Find an order \U0001F600"
# Assembled here so that no secret scanner mistakes this file for a leak.
TOKEN = "ghp_" + "a1B2" * 9
NOW = 1_800_000_000.0
MODEL_ENTRY = {
    "models": [{"max_x": 1.0, "p": 0.9}],
    "escalation_thresholds": 0.7,
    "venn_abers": [{"max_x": 1.0, "p0": 0.4, "p1": 0.6}],
    "profile_meta": {"fitted_at": NOW - 86400.0, "samples": 100},
}


def _tools(**changes):
    return [{"name": "orders.find", "description": "Find an order", **changes},
            {"name": "calendar.list", "description": "List events"}]


class LocalCase(unittest.TestCase):
    """A home folder, a settings file and a state folder of its own. Nothing can reach the network."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / "settings.json"
        self.state = self.root / "state"
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("DR_", "AVDR_", "AVPR_"))}
        env.update(HOME=str(self.root), USERPROFILE=str(self.root), DR_CONFIG=str(self.config),
                   DR_STATE_DIR=str(self.state), BIZROUTER_API_KEY="test-only")
        for change in (patch.dict(os.environ, env, clear=True),
                       patch.object(providers, "_exchange", side_effect=AssertionError("network attempt"))):
            change.start()
            self.addCleanup(change.stop)

    def write(self, settings):
        self.config.write_text(json.dumps(settings), encoding="utf-8")

    def doctor(self, settings=None, now=NOW, args=()):
        if settings is not None:
            self.write(settings)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(doctor.time, "time", return_value=now):
            code = doctor.main(list(args))
        report = json.loads(out.getvalue())
        checks = {check["name"]: (check["status"], check["detail"]) for check in report["checks"]}
        return code, report, checks, out.getvalue()

    def route(self, prompt, settings=None):
        if settings is not None:
            self.write(settings)
        with patch.object(router, "Client", return_value=OfflineClient()):
            return router.route(prompt)


class BrokenTextTests(LocalCase):
    def test_a_broken_character_is_reported_instead_of_ending_doctor(self):
        second_half = {"description": "Find an order \ude00"}
        for name, changes in {"description": {"description": HALF}, "examples": {"examples": ["orders", HALF]},
                              "second half": second_half}.items():
            with self.subTest(field=name):
                code, report, checks, raw = self.doctor({"catalog": _tools(**changes)})
                self.assertEqual(checks["settings"], ("degraded", "broken_text=catalog"))
                self.assertEqual(checks["vector_index"], ("degraded", "missing_2_of_2_vectors"))
                self.assertEqual(report["facts"]["broken_text"], ["catalog"])
                self.assertTrue(report["facts"]["config_valid"])
                self.assertEqual((code, report["ready"], report["state"]), (0, True, "degraded"))
                self.assertNotIn("ud83d", raw)
                self.assertNotIn("ude00", raw)
                whole = json.loads(json.dumps(changes).replace("\\ud83d", "\\ude00").replace("\\ude00", "\\ud83d\\ude00"))
                self.assertEqual(self.doctor({"catalog": _tools(**whole)})[2]["settings"], ("ok", "valid"))

    def test_labels_are_checked_too(self):
        # With an empty catalog every other check passes, so the overall state shows this check alone.
        code, report, checks, _ = self.doctor({"catalog": [], "labels": {"orders": HALF, "other": "Else"}})
        self.assertEqual(checks["settings"], ("degraded", "broken_text=labels"))
        self.assertEqual((code, report["state"]), (0, "degraded"))
        code, report, checks, _ = self.doctor({"catalog": [], "labels": {"orders": WHOLE, "other": "Else"}})
        self.assertEqual((checks["settings"], report["state"]), (("ok", "valid"), "passed"))
        self.assertEqual(report["facts"]["broken_text"], [])
        both = {"catalog": _tools(description=HALF), "labels": {"orders": HALF, "other": "Else"}}
        self.assertEqual(self.doctor(both)[2]["settings"], ("degraded", "broken_text=catalog,labels"))

    def test_only_text_that_a_request_or_a_key_is_built_from_counts(self):
        body = {"catalog": _tools(body=HALF)}
        self.assertEqual(self.doctor(body)[2]["settings"], ("ok", "valid"))
        self.assertEqual(self.doctor({**body, "content_key_order": True})[2]["settings"],
                         ("degraded", "broken_text=catalog"))
        self.assertEqual(self.doctor({"catalog": _tools(note=HALF)})[2]["settings"], ("ok", "valid"))
        self.assertEqual(self.doctor({"_comment": HALF})[2]["settings"], ("degraded", "unknown_keys=1:_comment"))

    def test_the_report_agrees_with_routing(self):
        # The statement behind `broken_text`: a request that uses the text fails, and other requests do not.
        find, write = "find a tool to search orders", "write a greeting"
        cases = [{"catalog": _tools()}, {"catalog": _tools(description=WHOLE)}, {"catalog": _tools(body=HALF)},
                 {"catalog": _tools(description=HALF)}, {"catalog": _tools(examples=[HALF])},
                 {"catalog": _tools(body=HALF), "content_key_order": True}]
        found = []
        for settings in cases:
            with self.subTest(settings=settings):
                broken = self.doctor(settings)[1]["facts"]["broken_text"] == ["catalog"]
                self.assertFalse(self.route(write).failed)
                if broken:
                    with self.assertRaises(UnicodeEncodeError):
                        self.route(find)
                else:
                    self.assertFalse(self.route(find).failed)
                found.append(broken)
        self.assertEqual(found, [False, False, False, True, True, True])
        labels = {"labels": {"orders": HALF, "other": "Else"}}
        self.assertEqual(self.doctor(labels)[1]["facts"]["broken_text"], ["labels"])
        outcome = router.route("classify <route-input>delivery question</route-input>")
        self.assertTrue(outcome.failed)
        self.assertIn("(invalid_input, before_send)", outcome.message)

    def test_with_the_digest_on_the_settings_fail_as_they_do_in_the_hook(self):
        for name, changes in {"description": {"description": HALF}, "schema": {"schema": {"title": HALF}}}.items():
            with self.subTest(field=name):
                settings = {"catalog": _tools(**changes), "catalog_digest": True}
                code, report, checks, _ = self.doctor(settings)
                self.assertEqual(checks["settings"], ("failed", "invalid:catalog"))
                self.assertEqual((code, report["ready"], report["facts"]["config_valid"]), (1, False, False))
                self.assertEqual(report["facts"]["broken_text"], ["catalog"])
                labels = {**settings, "labels": {"orders": HALF, "other": "Else"}}
                self.assertEqual(self.doctor(labels)[1]["facts"]["broken_text"], ["catalog", "labels"])
                self.write(settings)
                self.assertTrue(self.route("write a greeting").message.startswith("Invalid local settings"))
                whole = json.loads(json.dumps(settings).replace("\\ud83d", "\\ud83d\\ude00"))
                self.assertEqual(self.doctor(whole)[2]["settings"], ("ok", "valid"))
                self.assertFalse(self.route("write a greeting").failed)
        # An example takes no part in the digest, so the hook keeps the settings.
        settings = {"catalog": _tools(examples=[HALF]), "catalog_digest": True, "daily_call_cap": 5}
        code, report, checks, _ = self.doctor(settings)
        self.assertEqual((code, checks["settings"]), (0, ("degraded", "broken_text=catalog")))
        self.assertEqual(report["facts"]["daily_call_cap"], 5)
        self.assertFalse(self.route("write a greeting").failed)
        # Without the digest nothing reads a schema.
        self.assertEqual(self.doctor({"catalog": _tools(schema={"title": HALF})})[2]["settings"], ("ok", "valid"))

    def test_doctor_keeps_no_digest_of_its_own(self):
        self.doctor({"catalog": _tools(), "catalog_digest": True})
        self.assertFalse((self.state / catalog.CATALOG_DIGEST_FILE).exists())


class UnknownModelTests(LocalCase):
    def test_a_token_in_the_place_of_a_model_name_is_counted_and_never_printed(self):
        for block, value in MODEL_ENTRY.items():
            with self.subTest(block=block):
                code, report, checks, raw = self.doctor({"catalog": [], "calibration": {block: {TOKEN: value}}})
                self.assertEqual(checks["settings"], ("degraded", f"unknown_models=1:calibration.{block}"))
                self.assertEqual(report["facts"]["unknown_calibration_models"], {"count": 1, "blocks": [block]})
                self.assertEqual((code, report["ready"], report["state"]), (0, True, "degraded"))
                self.assertNotIn(TOKEN, raw)
                self.assertNotIn(TOKEN[4:], raw)
                self.assertEqual(checks["calibration_profile"], ("skipped", "no_calibration_profile"))

    def test_the_names_the_router_looks_up_are_accepted_everywhere(self):
        blocks = {block: dict.fromkeys(DECISION_MODELS, value) for block, value in MODEL_ENTRY.items()}
        _, report, checks, _ = self.doctor({"catalog": [], "calibration": blocks})
        self.assertEqual((checks["settings"], report["state"]), (("ok", "valid"), "passed"))
        self.assertEqual(report["facts"]["unknown_calibration_models"], {"count": 0, "blocks": []})
        self.assertEqual(set(report["measured"]["calibration_profile"]["models"]), set(DECISION_MODELS))
        # No other name can be looked up: the client answers for these models only.
        client = providers.Client(providers.time.monotonic() + 5)
        for name in (JEV.replace("latest", "lates"), JEV.upper(), JEV + " ", providers.EMBED, providers.RERANK):
            with self.subTest(name=name):
                with self.assertRaises(providers.ProviderError) as caught:
                    client.decide(name, "state", {})
                self.assertEqual(caught.exception.code, "unsupported_model")
                blocks = {"models": {name: MODEL_ENTRY["models"]}}
                self.assertEqual(self.doctor({"calibration": blocks})[2]["settings"],
                                 ("degraded", "unknown_models=1:calibration.models"))

    def test_every_entry_counts_and_known_ones_stay(self):
        blocks = {block: {JEV: value, "typesafe/jev-lates": value, WIZ: value} for block, value in MODEL_ENTRY.items()}
        blocks["models"][TOKEN] = MODEL_ENTRY["models"]
        _, report, checks, raw = self.doctor({"calibration": blocks})
        names = ["escalation_thresholds", "models", "profile_meta", "venn_abers"]
        self.assertEqual(report["facts"]["unknown_calibration_models"], {"count": 5, "blocks": names})
        self.assertEqual(checks["settings"][1], "unknown_models=5:" + ",".join("calibration." + n for n in names))
        self.assertEqual(set(report["measured"]["calibration_profile"]["models"]), {JEV, WIZ})
        self.assertNotIn("jev-lates\"", raw)

    def test_the_age_check_looks_at_profiles_that_can_apply(self):
        old = {"fitted_at": NOW - 90 * 86400.0, "samples": 100}
        fresh = {"fitted_at": NOW - 86400.0, "samples": 100}

        def age(meta):
            _, report, checks, raw = self.doctor({"calibration": {"profile_meta": meta, "profile_max_age_days": 30}})
            self.assertNotIn(TOKEN, raw)
            self.assertEqual(report["measured"]["calibration_profile"]["max_age_days"], 30.0)
            return checks["calibration_profile"], report["measured"]["calibration_profile"]["any_stale"]

        self.assertEqual(age({JEV: old, TOKEN: old}), (("degraded", "stale_profile:" + JEV), True))
        self.assertEqual(age({JEV: fresh, TOKEN: old}), (("ok", "profiles_fresh"), False))
        self.assertEqual(age({TOKEN: old}), (("skipped", "no_calibration_profile"), False))
        self.assertEqual(age({GEMINI: old, PPLX: old}), (("degraded", f"stale_profile:{GEMINI},{PPLX}"), True))

    def test_every_block_keyed_by_model_name_is_covered(self):
        keyed = {field.name for field in dataclasses.fields(calibration.CalibrationConfig)
                 if field.default_factory is dict}
        self.assertEqual(set(doctor._MODEL_BLOCKS.values()), keyed)
        self.assertLess(set(doctor._MODEL_BLOCKS), set(calibration._CALIBRATION_KEYS))

    def test_an_unknown_model_changes_no_answer(self):
        prompt = "is this correct? <route-input>two plus two is four</route-input>"
        base = {"calibration": {"escalation_thresholds": {JEV: 0.7}}}
        typo = {"calibration": {"escalation_thresholds": {JEV: 0.7, "typesafe/jev-lates": 0.99}}}
        first = self.route(prompt, base)
        self.assertFalse(first.failed, first.message)
        self.assertEqual(self.route(prompt, typo), first)


class CatalogDigestTests(LocalCase):
    def check(self, settings):
        return catalog.check_catalog_digest(settings)["changed"]

    def test_without_a_catalog_the_built_in_one_counts_and_nothing_else(self):
        built_in = catalog.catalog_digest({"catalog": catalog.BUILTIN})
        self.assertEqual(catalog.catalog_digest({}), built_in)
        self.assertNotEqual(catalog.catalog_digest({"catalog": []}), built_in)
        others = {key: value for key, value in _every_setting().items() if key != "catalog"}
        self.assertGreater(len(others), 40)
        for key, value in {**others, "typo": {"name": "x", "description": "y"}, "note": '{"name": "note"}'}.items():
            with self.subTest(key=key):
                self.assertEqual(catalog.catalog_digest({key: value}), built_in)
                self.assertEqual(catalog.catalog_digest({key: value, "catalog": _tools()}),
                                 catalog.catalog_digest({"catalog": _tools()}))

    def test_a_catalog_keeps_the_digest_of_earlier_versions(self):
        # Computed with v0.20.0. The telemetry holds the first digits, so another value would look like a change.
        settings = {"catalog": _tools(schema={"type": "object"}, examples=["orders"], body="Text"), "labels": {}}
        self.assertEqual(catalog.catalog_digest(settings),
                         "43505ac66d27fb504cc2dcdecffc6ca257d4327bd459e13b0021551ca2218698")
        mixed = {"catalog": [
            {"name": "Zeta", "description": "주문을  찾는다 \U0001F600", "inputSchema": {"b": 1, "a": 2}, "parameters": {"p": []}},
            {"name": "alpha", "description": "List events", "parameters": {"type": "object"}}]}
        self.assertEqual(catalog.catalog_digest(mixed), "2728dd29226357ae8c91471d80ce69d8e6008f7c3184dd6077a709b562d2d0c3")

    def test_names_descriptions_and_schemas_count_and_the_rest_of_an_entry_does_not(self):
        plain = catalog.catalog_digest({"catalog": _tools()})
        for key in ("schema", "inputSchema", "parameters"):
            with self.subTest(key=key):
                first = catalog.catalog_digest({"catalog": _tools(**{key: {"type": "object"}})})
                second = catalog.catalog_digest({"catalog": _tools(**{key: {"type": "string"}})})
                self.assertEqual(len({plain, first, second}), 3)
        self.assertNotEqual(catalog.catalog_digest({"catalog": _tools(name="orders.get")}), plain)
        self.assertEqual(catalog.catalog_digest({"catalog": _tools(body="Text", examples=["x"], note=1)}), plain)
        self.assertEqual(catalog.catalog_digest({"catalog": _tools()[::-1]}), plain)

    def test_changes_between_the_built_in_catalog_and_another_one_are_reported(self):
        self.assertIsNone(self.check({}))
        self.assertIs(self.check({"labels": {}}), False)
        self.assertIs(self.check({"catalog": _tools()}), True)
        self.assertIs(self.check({"catalog": _tools(), "labels": {}}), False)
        self.assertIs(self.check({"catalog": _tools(description="Find a purchase order")}), True)
        self.assertIs(self.check({}), True)
        self.assertIs(self.check({}), False)

    def test_the_file_of_an_earlier_version_is_left_alone(self):
        # Two hosts can run different versions on one state folder. The older one hashes other settings too, so
        # each side must keep a record of its own or both would report changes that never happened.
        self.state.mkdir(mode=0o700)
        old = self.state / "catalog_digest.json"
        old.write_text(json.dumps({"digest": "0" * 64}) + "\n", encoding="utf-8")
        before = old.read_bytes()
        self.assertIsNone(self.check({}))
        self.assertIs(self.check({"labels": {}}), False)
        self.assertIs(self.check({"catalog": _tools()}), True)
        self.assertEqual(old.read_bytes(), before)
        self.assertEqual({path.name for path in self.state.iterdir()}, {"catalog_digest.json", catalog.CATALOG_DIGEST_FILE})

    def test_broken_text_in_another_setting_does_not_drop_the_settings(self):
        # A label called "name" went into the digest before, and broken text there dropped every setting.
        for label in ("name", "description", "orders"):
            with self.subTest(label=label):
                settings = {"catalog_digest": True, "daily_call_cap": 5, "labels": {label: HALF, "other": "Else"}}
                code, report, checks, _ = self.doctor(settings)
                self.assertEqual((code, checks["settings"]), (0, ("degraded", "broken_text=labels")))
                self.assertFalse(self.route("write a greeting").failed)

    def test_the_hook_warns_about_the_catalog_only(self):
        tail = "Catalog digest changed since last run."
        on = {"catalog_digest": True}
        steps = [(on, False), ({**on, "labels": {"orders": "Order questions", "other": "Else"}}, False),
                 ({**on, "shadow_policy": {"enabled": False}}, False), (on, False),
                 ({**on, "catalog": _tools()}, True), ({**on, "catalog": _tools(), "labels": {}}, False), (on, True)]
        for number, (settings, warned) in enumerate(steps):
            with self.subTest(step=number):
                outcome = self.route("write a greeting", settings)
                self.assertFalse(outcome.failed, outcome.message)
                self.assertEqual(tail in outcome.message, warned)

    def test_comparing_two_settings_files_uses_the_same_rule(self):
        def changed(before, after):
            return evidence.compare_inputs(
                evaluate._routing_context(before), evaluate._routing_context(after))["changed"]

        labels = {"labels": {"orders": "Order questions", "other": "Else"}}
        result = changed({}, labels)
        self.assertFalse(result["catalog_digest"])
        self.assertTrue(result["settings_except_catalog"])
        self.assertTrue(changed({}, {"catalog": _tools()})["catalog_digest"])


class ConfigFileTests(LocalCase):
    def settings_check(self):
        code, report, checks, _ = self.doctor()
        return code, checks["settings"], report["facts"]["config_file"]

    def test_a_variable_that_names_no_file_is_reported(self):
        self.write({})
        self.assertEqual(self.settings_check(), (0, ("ok", "valid"), "read"))
        self.config.unlink()
        self.assertEqual(self.settings_check(), (0, ("degraded", "file_not_read:DR_CONFIG"), "not_read"))
        self.config.mkdir()  # a folder is no settings file either
        self.assertEqual(self.settings_check(), (0, ("degraded", "file_not_read:DR_CONFIG"), "not_read"))
        self.assertTrue(self.doctor()[1]["ready"])

    def test_the_older_variables_are_named_as_they_were_set(self):
        for name in ("AVDR_CONFIG", "AVPR_CONFIG"):
            with self.subTest(variable=name):
                value = os.environ.pop("DR_CONFIG", None) or os.environ.pop("AVDR_CONFIG")
                os.environ[name] = value
                self.assertEqual(self.settings_check(), (0, ("degraded", f"file_not_read:{name}"), "not_read"))

    def test_a_new_installation_without_a_file_is_fine(self):
        del os.environ["DR_CONFIG"]
        self.assertEqual(self.settings_check(), (0, ("ok", "valid"), "none"))
        folder = self.root / ".decision-router"
        folder.mkdir()
        self.assertEqual(self.settings_check(), (0, ("ok", "valid"), "none"))
        (folder / "config.json").write_text('{"typo": 1}', encoding="utf-8")
        self.assertEqual(self.settings_check(), (0, ("degraded", "unknown_keys=1:typo"), "read"))

    def test_a_file_in_the_home_folder_that_is_not_read_is_reported(self):
        del os.environ["DR_CONFIG"]
        (self.root / ".decision-router" / "config.json").mkdir(parents=True)
        self.assertEqual(self.settings_check(), (0, ("degraded", "file_not_read:home"), "not_read"))
        # A settings folder that is a link is never followed; the hook then uses its defaults.
        with patch.object(catalog, "_is_real_dir", return_value=False):
            self.assertEqual(self.settings_check(), (0, ("degraded", "file_not_read:home"), "not_read"))

    def test_a_path_that_leads_to_no_home_folder_is_an_error(self):
        # The hook fails on every request with such a path, so this is worse than a file that is not there.
        os.environ["DR_CONFIG"] = "~no-such-user-0210/settings.json"
        with self.assertRaises(RuntimeError):
            self.route("write a greeting")
        self.assertEqual(self.settings_check(), (1, ("failed", "invalid:DR_CONFIG"), None))
        # The certificate check reads the settings again.
        certificate = self.root / "certificate.json"
        certificate.write_text("{}", encoding="utf-8")
        code, _, checks, _ = self.doctor(args=["--certificate", str(certificate)])
        self.assertEqual((code, checks["settings"][1], checks["certificate"]),
                         (1, "invalid:DR_CONFIG", ("degraded", "spec_sha256_differs")))

    def test_a_relative_path_stays_an_error(self):
        os.environ["DR_CONFIG"] = "settings.json"
        self.assertEqual(self.settings_check(), (1, ("failed", "invalid:DR_CONFIG"), None))


class CombinedReportTests(LocalCase):
    def test_all_findings_are_listed_in_one_detail(self):
        settings = {"typo": 1, "calibration": {"models": {TOKEN: MODEL_ENTRY["models"]}},
                    "labels": {"orders": HALF, "other": "Else"}}
        code, report, checks, _ = self.doctor(settings)
        self.assertEqual(checks["settings"], (
            "degraded", "unknown_keys=1:typo;unknown_models=1:calibration.models;broken_text=labels"))
        self.assertEqual(code, 0)
        self.assertEqual(report["schema"], "avdr.doctor/1")

    def test_settings_that_fail_show_the_limits_the_hook_really_has(self):
        broken = {"catalog": _tools(description=HALF), "catalog_digest": True}
        wrong = {"catalog": _tools(body=5)}
        for settings, detail in ((broken, "invalid:catalog"), (wrong, "invalid:catalog[].body")):
            with self.subTest(detail=detail):
                _, report, checks, _ = self.doctor({**settings, "daily_call_cap": 5})
                self.assertEqual(checks["settings"], ("failed", detail))
                self.assertIsNone(report["facts"]["daily_call_cap"])
                self.assertEqual(checks["daily_usage"][1], self.doctor({})[2]["daily_usage"][1])
        self.assertEqual(self.doctor({"daily_call_cap": 5})[1]["facts"]["daily_call_cap"], 5)

    def test_settings_that_fail_give_no_counts_that_were_not_reached(self):
        code, report, checks, _ = self.doctor({"calibration": {"models": {TOKEN: "wrong"}}, "typo": 1})
        self.assertEqual((code, checks["settings"]), (1, ("failed", "invalid:calibration.models")))
        facts = report["facts"]
        self.assertEqual((facts["config_file"], facts["unknown_settings_keys"]["count"]), ("read", 1))
        self.assertIsNone(facts["unknown_calibration_models"])
        self.assertIsNone(facts["broken_text"])


if __name__ == "__main__":
    unittest.main()
