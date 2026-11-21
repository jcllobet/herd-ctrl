import json
import tempfile
import unittest
from pathlib import Path

from pastor.contract import (ACTS_BY_MODE, SCHEMAS, AgentCard, Budget, DataItem, Decision, DecisionRecord, Envelope,
                             Message, Participant, PastorEvent, PlanStep, Reach, Receipt, Recipient, TaskPart, Thread,
                             Wake, parse)
from pastor.contract.schema import load_schemas
from pastor.platform import PastorError

CONTRACT = Path(__file__).resolve().parents[1] / "pastor" / "contract"


class FixtureTest(unittest.TestCase):
    def test_every_schema_has_valid_and_invalid_fixtures(self):
        for name in SCHEMAS:
            fixture = json.loads((CONTRACT / "fixtures" / f"{name}.json").read_text())
            self.assertTrue(fixture["valid"] and fixture["invalid"], name)

    def test_fixtures_parse_or_fail_at_their_labeled_field(self):
        for path in sorted((CONTRACT / "fixtures").glob("*.json")):
            name, fixture = path.stem, json.loads(path.read_text())
            for value in fixture["valid"]:
                with self.subTest(schema=name, valid=value):
                    self.assertIs(parse(name, value), value)
            for case in fixture["invalid"]:
                with self.subTest(schema=name, invalid=case["path"]), self.assertRaises(PastorError) as caught:
                    parse(name, case["value"])
                self.assertEqual(caught.exception.code, "invalid_input")
                self.assertTrue(caught.exception.message.startswith(case["path"] + ":"), caught.exception.message)
                self.assertIn(name, caught.exception.hint)

    def test_the_mock_feed_matches_the_frozen_event_schema(self):
        lines = (CONTRACT / "mock-events.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 58)
        for line in lines:
            parse("event@1", json.loads(line))


class TypesTest(unittest.TestCase):
    SHAPES = [
        (AgentCard, "agent_card@1", ()), (Reach, "agent_card@1", ("reach",)),
        (Envelope, "envelope@1", ()), (Recipient, "envelope@1", ("to", "items")),
        (DataItem, "envelope@1", ("data", "items")), (Message, "message@1", ()),
        (Receipt, "receipt@1", ()), (Thread, "thread@1", ()), (Participant, "thread@1", ("participants", "items")),
        (Decision, "decision@1", ()), (Budget, "decision@1", ("budget",)),
        (DecisionRecord, "decision_record@1", ()), (PlanStep, "decision_record@1", ("plan", "items")),
        (TaskPart, "task_part@1", ()), (PastorEvent, "event@1", ()), (Wake, "wake@1", ()),
    ]

    def test_each_typed_shape_has_its_schemas_required_and_optional_keys(self):
        for shape, name, path in self.SHAPES:
            schema = SCHEMAS[name]
            for step in path:
                schema = schema["items"] if step == "items" else schema["properties"][step]
            required = set(schema.get("required", ()))
            with self.subTest(shape=shape.__name__):
                self.assertEqual(set(shape.__required_keys__), required)
                self.assertEqual(set(shape.__optional_keys__), set(schema["properties"]) - required)

    def test_acts_by_mode_cover_every_decision_mode_with_contract_acts(self):
        modes = SCHEMAS["decision@1"]["properties"]["mode"]["enum"]
        acts = set(SCHEMAS["envelope@1"]["properties"]["act"]["enum"])
        self.assertEqual(sorted(ACTS_BY_MODE), sorted(modes))
        for mode, allowed in ACTS_BY_MODE.items():
            self.assertLessEqual(set(allowed), acts, mode)


class ParseTest(unittest.TestCase):
    def test_a_schema_using_a_keyword_parse_does_not_implement_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "odd@1.schema.json").write_text(json.dumps(
                {"$id": "odd@1", "type": "object", "properties": {"x": {"type": "string", "pattern": "^a"}}}))
            with self.assertRaisesRegex(ValueError, "pattern"):
                load_schemas(Path(folder))

    def test_a_boolean_is_not_an_integer(self):
        with self.assertRaises(PastorError):
            parse("inbox_request@1", {"after_seq": True})


if __name__ == "__main__":
    unittest.main()
