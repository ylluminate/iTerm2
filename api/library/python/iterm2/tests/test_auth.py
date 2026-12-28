"""Tests for iterm2.auth."""

import pathlib
from types import SimpleNamespace

import pytest

import iterm2.auth


def fake_appkit(info):
    bundle = SimpleNamespace(infoDictionary=lambda: info)
    return SimpleNamespace(NSBundle=SimpleNamespace(mainBundle=lambda: bundle))


def _make_fake_popen(stdout: bytes, stderr: bytes, returncode: int):
    class FakePopen:
        def __init__(self, *args, **kwargs):
            self.returncode = returncode

        def communicate(self, input=None):
            return stdout, stderr

    return FakePopen


def test_background_context_restores_an_existing_value(monkeypatch):
    info = {"LSBackgroundOnly": "0"}
    monkeypatch.setattr(iterm2.auth, "gAppKitAvailable", True)
    monkeypatch.setattr(iterm2.auth, "AppKit", fake_appkit(info), raising=False)

    with iterm2.auth.LSBackgroundContextManager():
        assert info["LSBackgroundOnly"] == "1"

    assert info == {"LSBackgroundOnly": "0"}


def test_background_context_removes_a_value_it_added(monkeypatch):
    info = {}
    monkeypatch.setattr(iterm2.auth, "gAppKitAvailable", True)
    monkeypatch.setattr(iterm2.auth, "AppKit", fake_appkit(info), raising=False)

    with iterm2.auth.LSBackgroundContextManager():
        assert info["LSBackgroundOnly"] == "1"

    assert info == {}


@pytest.mark.parametrize("code", [-2740, -2741])
def test_command_line_runner_recognizes_old_iterm2_error_codes(monkeypatch, code):
    stderr = f"38:45: syntax error: expected end of line. ({code})\n".encode()
    monkeypatch.setattr(
        iterm2.auth.subprocess, "Popen", _make_fake_popen(b"", stderr, 1)
    )

    runner = iterm2.auth.CommandLineApplescriptRunner("tell app to fail")
    runner.execute()
    assert runner.has_error()
    assert runner.get_error() == code
    assert isinstance(runner.get_error(), int)

    with pytest.raises(
        iterm2.auth.AuthenticationException, match="iTerm2 version too old"
    ):
        iterm2.auth.request_cookie_and_key(
            True, "MyApp", iterm2.auth.CommandLineApplescriptRunner
        )


def test_command_line_runner_handles_unmatched_empty_and_multiline_stderr(monkeypatch):
    # Unmatched stderr (no N:M: prefix or trailing (code)).
    monkeypatch.setattr(
        iterm2.auth.subprocess,
        "Popen",
        _make_fake_popen(b"", b"osascript: /dev/stdin: permission denied\n", 1),
    )
    runner = iterm2.auth.CommandLineApplescriptRunner("script")
    runner.execute()
    assert runner.get_error() is None
    assert runner.get_error_reason() == "osascript: /dev/stdin: permission denied"
    with pytest.raises(
        iterm2.auth.AuthenticationException,
        match="osascript: /dev/stdin: permission denied",
    ):
        iterm2.auth.request_cookie_and_key(
            True, "MyApp", iterm2.auth.CommandLineApplescriptRunner
        )

    # Empty stderr with nonzero exit code.
    monkeypatch.setattr(iterm2.auth.subprocess, "Popen", _make_fake_popen(b"", b"", 1))
    runner2 = iterm2.auth.CommandLineApplescriptRunner("script")
    runner2.execute()
    assert runner2.get_error() is None
    assert "1" in runner2.get_error_reason()
    with pytest.raises(iterm2.auth.AuthenticationException):
        iterm2.auth.request_cookie_and_key(
            True, "MyApp", iterm2.auth.CommandLineApplescriptRunner
        )

    # Multiline stderr with standard prefix and trailing code.
    monkeypatch.setattr(
        iterm2.auth.subprocess,
        "Popen",
        _make_fake_popen(b"", b"10:20: line one\nline two (-1743)\n", 1),
    )
    runner3 = iterm2.auth.CommandLineApplescriptRunner("script")
    runner3.execute()
    assert runner3.get_error() == -1743
    assert runner3.get_error_reason() == "line one\nline two"


def test_command_line_runner_uses_final_error_code_on_multiline_stderr(monkeypatch):
    # Localized two-line message containing an incidental (-2740) on line 1
    # and the real failure (-1728) at the end must stay on the ordinary error
    # path and keep both lines intact.
    ordinary_stderr = b"10:20: Fehler: ung\xc3\xbcltig (-2740)\nzweite Zeile (-1728)\n"
    monkeypatch.setattr(
        iterm2.auth.subprocess, "Popen", _make_fake_popen(b"", ordinary_stderr, 1)
    )
    with pytest.raises(iterm2.auth.AuthenticationException) as exc_info:
        iterm2.auth.request_cookie_and_key(
            True, "MyApp", iterm2.auth.CommandLineApplescriptRunner
        )
    assert str(exc_info.value) == "Fehler: ung\u00fcltig (-2740)\nzweite Zeile"

    # Changing only the final code to (-2740) triggers old-version guidance.
    old_version_stderr = (
        b"10:20: Fehler: ung\xc3\xbcltig (-2740)\nzweite Zeile (-2740)\n"
    )
    monkeypatch.setattr(
        iterm2.auth.subprocess, "Popen", _make_fake_popen(b"", old_version_stderr, 1)
    )
    with pytest.raises(
        iterm2.auth.AuthenticationException, match="iTerm2 version too old"
    ):
        iterm2.auth.request_cookie_and_key(
            True, "MyApp", iterm2.auth.CommandLineApplescriptRunner
        )


def test_is_running_error_raises_and_does_not_request_cookie():
    scripts = []

    class FailingIsRunningRunner:
        def __init__(self, script):
            scripts.append(script)

        def execute(self):
            pass

        def has_error(self):
            return True

        def get_error(self):
            return -1743

        def get_error_reason(self):
            return "Not authorized to send Apple events"

        def get_string(self):
            raise AssertionError("get_string must not be called when has_error is True")

    with pytest.raises(
        iterm2.auth.AuthenticationException,
        match="Not authorized to send Apple events",
    ):
        iterm2.auth.request_cookie_and_key(False, "MyApp", FailingIsRunningRunner)

    assert len(scripts) == 1


def test_is_running_yes_and_no_paths():
    # "no" stops after the first script.
    scripts_no = []

    class NotRunningRunner:
        def __init__(self, script):
            scripts_no.append(script)

        def execute(self):
            pass

        def has_error(self):
            return False

        def get_string(self):
            return "no"

    with pytest.raises(iterm2.auth.AuthenticationException, match="iTerm2 not running"):
        iterm2.auth.request_cookie_and_key(False, "MyApp", NotRunningRunner)
    assert len(scripts_no) == 1

    # "yes" proceeds to request cookie and key.
    responses = iter(["yes", "cookie-val key-val"])
    scripts_yes = []

    class RunningRunner:
        def __init__(self, script):
            scripts_yes.append(script)

        def execute(self):
            self._out = next(responses)

        def has_error(self):
            return False

        def get_string(self):
            return self._out

    assert (
        iterm2.auth.request_cookie_and_key(False, "MyApp", RunningRunner)
        == "cookie-val key-val"
    )
    assert len(scripts_yes) == 2


def test_applescript_escapes_app_name_and_it2_app_path(monkeypatch):
    scripts = []

    class RecordingRunner:
        def __init__(self, script):
            scripts.append(script)

        def execute(self):
            pass

        def has_error(self):
            return False

        def get_string(self):
            return "c k"

    monkeypatch.setenv("IT2_APP_PATH", '/tmp/My "Dev"\\iTerm2\n\r\t.app')
    bad_name = 'script "a"\\b\nc\rd\te'
    iterm2.auth.request_cookie_and_key(True, bad_name, RecordingRunner)
    assert len(scripts) == 1
    expected_target = 'application "/tmp/My \\"Dev\\"\\\\iTerm2\\n\\r\\t.app"'
    expected_name = 'script \\"a\\"\\\\b\\nc\\rd\\te'
    assert scripts[0] == (
        f'tell {expected_target} to request cookie and key for app named "{expected_name}"'
    )
    assert "\n" not in scripts[0]
    assert "\r" not in scripts[0]

    # Path returned by get_script_name() is converted and escaped too.
    scripts.clear()
    monkeypatch.delenv("IT2_APP_PATH", raising=False)
    monkeypatch.setattr(
        iterm2.auth, "get_script_name", lambda: pathlib.Path('my "script".py')
    )
    iterm2.auth.request_cookie_and_key(True, None, RecordingRunner)
    assert scripts[0] == (
        'tell application "iTerm2" to request cookie and key for app named "my \\"script\\".py"'
    )


def test_appkit_runner_missing_error_keys_does_not_crash(monkeypatch):
    def make_foundation(err_dict):
        class FakeNSAppleScript:
            def initWithSource_(self, script):
                return self

            def executeAndReturnError_(self, err):
                return (None, err_dict)

        return SimpleNamespace(
            NSAppleScript=SimpleNamespace(alloc=lambda: FakeNSAppleScript())
        )

    monkeypatch.setattr(iterm2.auth, "gAppKitAvailable", True)

    monkeypatch.setattr(iterm2.auth, "Foundation", make_foundation({}), raising=False)
    runner = iterm2.auth.AppKitApplescriptRunner("script")
    runner.execute()
    assert runner.has_error()
    assert runner.get_error() is None
    assert runner.get_error_reason() == "AppleScript execution failed"

    monkeypatch.setattr(iterm2.auth, "Foundation", make_foundation(None), raising=False)
    runner_none = iterm2.auth.AppKitApplescriptRunner("script")
    runner_none.execute()
    assert runner_none.has_error()
    assert runner_none.get_error() is None
    assert runner_none.get_error_reason() == "AppleScript execution failed"

    monkeypatch.setattr(
        iterm2.auth,
        "Foundation",
        make_foundation({"NSAppleScriptErrorMessage": "full message"}),
        raising=False,
    )
    runner_msg = iterm2.auth.AppKitApplescriptRunner("script")
    runner_msg.execute()
    assert runner_msg.get_error() is None
    assert runner_msg.get_error_reason() == "full message"

    monkeypatch.setattr(
        iterm2.auth,
        "Foundation",
        make_foundation(
            {
                "NSAppleScriptErrorNumber": -2740,
                "NSAppleScriptErrorBriefMessage": "syntax error",
            }
        ),
        raising=False,
    )
    runner_brief = iterm2.auth.AppKitApplescriptRunner("script")
    runner_brief.execute()
    assert runner_brief.get_error() == -2740
    assert runner_brief.get_error_reason() == "syntax error"


def test_both_runners_handle_valid_single_line_and_multiline_diagnostics(monkeypatch):
    # Valid single-line control for CommandLineApplescriptRunner.
    monkeypatch.setattr(
        iterm2.auth.subprocess,
        "Popen",
        _make_fake_popen(b"cookie-1 key-1\n", b"", 0),
    )
    cli_ok = iterm2.auth.CommandLineApplescriptRunner('return "cookie-1 key-1"')
    cli_ok.execute()
    assert not cli_ok.has_error()
    assert cli_ok.get_string() == "cookie-1 key-1"

    # Valid single-line control and multiline diagnostic for AppKitApplescriptRunner.
    def make_foundation(result_tuple):
        class FakeNSAppleScript:
            def initWithSource_(self, script):
                return self

            def executeAndReturnError_(self, err):
                return result_tuple

        return SimpleNamespace(
            NSAppleScript=SimpleNamespace(alloc=lambda: FakeNSAppleScript())
        )

    monkeypatch.setattr(iterm2.auth, "gAppKitAvailable", True)
    ok_desc = SimpleNamespace(stringValue=lambda: "cookie-1 key-1")
    monkeypatch.setattr(
        iterm2.auth, "Foundation", make_foundation((ok_desc, None)), raising=False
    )
    appkit_ok = iterm2.auth.AppKitApplescriptRunner('return "cookie-1 key-1"')
    appkit_ok.execute()
    assert not appkit_ok.has_error()
    assert appkit_ok.get_string() == "cookie-1 key-1"

    monkeypatch.setattr(
        iterm2.auth,
        "Foundation",
        make_foundation(
            (
                None,
                {
                    "NSAppleScriptErrorNumber": -1743,
                    "NSAppleScriptErrorBriefMessage": "line one\nline two",
                },
            )
        ),
        raising=False,
    )
    appkit_ml = iterm2.auth.AppKitApplescriptRunner("script")
    appkit_ml.execute()
    assert appkit_ml.has_error()
    assert appkit_ml.get_error() == -1743
    assert appkit_ml.get_error_reason() == "line one\nline two"


@pytest.mark.parametrize("bad_reply", ["", "onlycookie", "a b c", " ", "cookie "])
def test_authenticate_rejects_malformed_cookie_and_key(monkeypatch, bad_reply):
    monkeypatch.delenv("ITERM2_COOKIE", raising=False)
    monkeypatch.setenv("ITERM2_KEY", "existing-key")
    monkeypatch.setattr(iterm2.auth, "applescript_auth_disabled", lambda: False)
    monkeypatch.setattr(iterm2.auth, "gAppKitAvailable", False)
    monkeypatch.setattr(
        iterm2.auth, "request_cookie_and_key", lambda *args, **kwargs: bad_reply
    )

    with pytest.raises(iterm2.auth.AuthenticationException):
        iterm2.auth.authenticate()

    assert "ITERM2_COOKIE" not in iterm2.auth.os.environ
    assert iterm2.auth.os.environ["ITERM2_KEY"] == "existing-key"


def test_authenticate_sets_cookie_and_key_on_valid_reply(monkeypatch):
    monkeypatch.delenv("ITERM2_COOKIE", raising=False)
    monkeypatch.delenv("ITERM2_KEY", raising=False)
    monkeypatch.setattr(iterm2.auth, "applescript_auth_disabled", lambda: False)
    monkeypatch.setattr(iterm2.auth, "gAppKitAvailable", False)
    monkeypatch.setattr(
        iterm2.auth,
        "request_cookie_and_key",
        lambda *args, **kwargs: "cookie123 key456",
    )

    assert iterm2.auth.authenticate() is True
    assert iterm2.auth.os.environ["ITERM2_COOKIE"] == "cookie123"
    assert iterm2.auth.os.environ["ITERM2_KEY"] == "key456"
