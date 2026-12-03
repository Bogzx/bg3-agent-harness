# pyright: basic
"""Review (bench PR, 2026-12-04): bg3bench submit takes a run of a suite that doesn't use tickets through the whole
flow.

SUBMIT.md: "The site takes community runs only for suites that use tickets ... bench-v0.11 doesn't, so its runs can't
be submitted." The CLI knows the suite's release (--release, default the installed suite's, which for bench-v0.11 has
no `tickets`), yet it packs, renders the evidence video and tells the submitter to upload it to YouTube. The refusal
comes only at the upload, after a render of minutes per run hour and a manual YouTube upload.
"""

from __future__ import annotations

import json

from test_cli import Env, Site


def test_submit_refuses_a_suite_without_tickets_before_rendering(tmp_path, capsys):
    with Site() as site:
        env = Env(tmp_path, site.url, ticket=False)
        doc = json.loads(env.release.read_text())
        del doc["tickets"]  # a suite like bench-v0.11
        env.release.write_text(json.dumps(doc))
        code, out = env.submit()
        err = capsys.readouterr().err
        assert env.renders == [], "rendered the evidence video of a run the site can't take"
        assert "YouTube" not in out
        assert code == 1 and "next:" in err
