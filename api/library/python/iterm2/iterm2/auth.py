from __future__ import annotations

try:
    import AppKit
    import Foundation

    gAppKitAvailable = True
except:
    gAppKitAvailable = False
import os
import pathlib
import re
import subprocess
import sys

import __main__


class AuthenticationException(Exception):
    pass


class AppKitApplescriptRunner:
    def __init__(self, script):
        assert gAppKitAvailable
        self._script = script

    def execute(self):
        s = Foundation.NSAppleScript.alloc().initWithSource_(self._script)
        self._value = s.executeAndReturnError_(None)

    def get_string(self):
        return self._value[0].stringValue()

    def has_error(self):
        return self._value[0] is None

    def get_error(self):
        err = self._value[1]
        if err is None:
            return None
        code = err.get("NSAppleScriptErrorNumber")
        return int(code) if code is not None else None

    def get_error_reason(self):
        err = self._value[1]
        if not err:
            return "AppleScript execution failed"
        reason = err.get("NSAppleScriptErrorBriefMessage") or err.get(
            "NSAppleScriptErrorMessage"
        )
        if reason:
            return str(reason)
        return str(err)


class CommandLineApplescriptRunner:
    def __init__(self, script):
        self._script = script.encode("utf-8")

    def execute(self):
        p = subprocess.Popen(
            ["/usr/bin/osascript", "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout, stderr = p.communicate(self._script)
        self._returncode = p.returncode
        self._output = stdout.decode("utf-8").rstrip()
        self._error = stderr.decode("utf-8").rstrip()

    def get_string(self):
        return self._output

    def has_error(self):
        return self._returncode != 0

    def get_error(self):
        result = re.search(r" \(((?:-?)[0-9]+)\)$", self._error)
        if result is None:
            return None
        return int(result.group(1))

    def get_error_reason(self):
        result = re.search(
            r"^[0-9]+:[0-9]+: (.*) \((?:-)?[0-9]+\)$", self._error, re.DOTALL
        )
        if result is not None:
            return result.group(1)
        if self._error:
            return self._error
        return f"osascript exited with status {self._returncode}"


def get_script_name():
    name = None
    if hasattr(__main__, "__file__"):
        fileName = __main__.__file__
        if os.path.basename(fileName) == "__main__.py":
            fileName = os.path.dirname(__main__.__file__)
        name = pathlib.Path(os.path.basename(fileName))
    elif len(sys.argv) > 0:
        name = os.path.basename(sys.argv[0])
    if not name:
        name = "Unknown"
    return name


def _escape_applescript_string(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _applescript_target():
    """Returns the AppleScript application clause for cookie requests.

    Honors IT2_APP_PATH so external callers can disambiguate when multiple
    iTerm2 builds are running (matching the it2 CLI's behavior).
    """
    path = os.environ.get("IT2_APP_PATH")
    if path:
        escaped = _escape_applescript_string(path)
        return f'application "{escaped}"'
    return 'application "iTerm2"'


def request_cookie_and_key(launch_if_needed: bool, myname: str | None, runner_class):
    target = _applescript_target()
    if not launch_if_needed:
        runner = runner_class(
            f"""
            if {target} is running then
                return "yes"
            else
                return "no"
            end if
            """
        )
        runner.execute()
        if runner.has_error():
            raise AuthenticationException(runner.get_error_reason())
        is_running = runner.get_string()
        if is_running == "no":
            raise AuthenticationException("iTerm2 not running")
    justName = myname
    if justName is None:
        justName = get_script_name()
    escaped_name = _escape_applescript_string(str(justName))
    runner = runner_class(
        f'tell {target} to request cookie and key for app named "{escaped_name}"'
    )
    runner.execute()
    if runner.has_error():
        error_code = runner.get_error()
        if error_code == -2740 or error_code == -2741:
            raise AuthenticationException("iTerm2 version too old")

        reason = runner.get_error_reason()
        raise AuthenticationException(reason)
    return runner.get_string()


class LSBackgroundContextManager:
    def __init__(self):
        assert gAppKitAvailable
        self.__value = (
            AppKit.NSBundle.mainBundle().infoDictionary().get("LSBackgroundOnly")
        )

    def __enter__(self):
        info = AppKit.NSBundle.mainBundle().infoDictionary()
        info["LSBackgroundOnly"] = "1"

    def __exit__(self, exc_type, exc_value, exc_traceback):
        info = AppKit.NSBundle.mainBundle().infoDictionary()
        if self.__value:
            info["LSBackgroundOnly"] = self.__value
        else:
            del info["LSBackgroundOnly"]


def applescript_auth_disabled():
    suite = os.environ.get("IT2_SUITE", "iTerm2")
    filename = os.path.expanduser(
        f"~/Library/Application Support/{suite}/disable-automation-auth"
    )
    try:
        magic = "61DF88DC-3423-4823-B725-22570E01C027"
        expected = filename.encode("utf-8").hex() + " " + magic
        stat = os.stat(filename, follow_symlinks=False)
        if stat.st_uid != 0:
            return False
        if stat.st_size != len(expected):
            return False
        with open(filename, "r") as f:
            return f.read() == expected
    except:
        return False


def authenticate(launch_if_needed: bool = False, myname: str | None = None) -> bool:
    """Attempts to authenticate before connecting to iTerm2 API.

    :param launch_if_needed: If iTerm2 is not running, try to launch it first.
    :param myname: Name of this script to show in the console.

    :returns: True if a cookie and key were fetched. False if an existing one
        was kept.

    Raises an :class:`~iterm2.AuthenticationException` exception if
    authentication fails.
    """
    if applescript_auth_disabled():
        return True
    if os.environ.get("ITERM2_COOKIE"):
        return False
    if gAppKitAvailable:
        with LSBackgroundContextManager() as _:
            cookie_and_key = request_cookie_and_key(
                launch_if_needed, myname, AppKitApplescriptRunner
            )
    else:
        cookie_and_key = request_cookie_and_key(
            launch_if_needed, myname, CommandLineApplescriptRunner
        )
    parts = cookie_and_key.split(" ")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise AuthenticationException("Invalid cookie and key returned by iTerm2")
    cookie, key = parts
    os.environ["ITERM2_COOKIE"] = cookie
    os.environ["ITERM2_KEY"] = key
    return True
