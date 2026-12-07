from pathlib import Path

from vinted import auth


def test_finds_the_login_window_left_open_on_the_profile(monkeypatch):
    profile = Path(r"C:\Users\me\AppData\Local\vinted-lister\browser-profile")
    procs = [
        (11, rf'"msedge.exe" --remote-debugging-port=54239 --user-data-dir={profile} --no-first-run about:blank'),
        (12, rf'"msedge.exe" --type=renderer --user-data-dir={profile} --remote-debugging-port=54239'),  # a tab
        (13, rf'"msedge.exe" --user-data-dir="{profile}" --no-first-run'),  # quoted, no debugging port
        (14, rf'"msedge.exe" --remote-debugging-port=1 --user-data-dir={profile}2'),  # another profile
        (15, r'"msedge.exe" --headless=new --user-data-dir="C:\Temp\other"'),
    ]
    monkeypatch.setattr(auth, "_browser_processes", lambda exe: procs)
    assert auth.leftover_browsers("msedge.exe", profile) == [(11, 54239), (13, None)]
