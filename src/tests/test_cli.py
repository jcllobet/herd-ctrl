import contextlib
import io
import json
import unittest
from unittest import mock

import pastor
from contract.platform import PastorError


def run(argv):
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        code = pastor.main(argv)
    return code, json.loads(err.getvalue()) if err.getvalue() else None


class CliTest(unittest.TestCase):
    def test_an_unknown_command_exits_1_with_a_json_error(self):
        for argv in (["nonsense"], []):
            with self.subTest(argv=argv):
                code, error = run(argv)
                self.assertEqual((code, error["error"]), (1, "invalid_input"))

    def test_a_command_whose_lane_has_not_landed_exits_2(self):
        def later(argv):
            raise NotImplementedError("daemon.run_daemon is built in lane L6")

        with mock.patch.dict(pastor.COMMANDS, {"later": later}):
            code, error = run(["later"])
        self.assertEqual((code, error["error"], error["hint"]), (2, "not_built", "daemon.run_daemon is built in lane L6"))

    def test_a_pastor_error_exits_1_with_its_code_and_hint(self):
        def fails(argv):
            raise PastorError("not_found", "no hub", "Start pastor serve.")

        with mock.patch.dict(pastor.COMMANDS, {"fails": fails}):
            self.assertEqual(run(["fails"]), (1, {"error": "not_found", "message": "no hub", "hint": "Start pastor serve."}))

    def test_install_needs_a_known_target(self):
        for argv in (["install"], ["install", "vim"]):
            with self.subTest(argv=argv):
                code, error = run(argv)
                self.assertEqual((code, error["error"]), (1, "invalid_input"))

    def test_send_and_status_go_to_the_daemon(self):
        seen = []
        with mock.patch("local.daemon.run_daemon", lambda argv: seen.append(argv) or 0):
            self.assertEqual(pastor.main(["send", "--to", "jan", "--text", "hi"]), 0)
            self.assertEqual(pastor.main(["status"]), 0)
        self.assertEqual(seen, [["send", "--to", "jan", "--text", "hi"], ["status"]])


if __name__ == "__main__":
    unittest.main()
