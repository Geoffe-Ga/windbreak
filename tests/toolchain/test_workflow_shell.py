"""The shell inside the workflow files passes the same lint as `scripts/` (#121).

The commit hook only sees `.sh` files, so a `run:` block could lose a quote and
nothing would say so until a file name with a space in it reached CI.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"

#: GitHub fills these in before the shell runs. A plain word stands in for each.
_GITHUB_EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)

#: Not a fault here: the file it can't follow only exists once the job has run.
_NOT_FOLLOWED = "SC1091"


def _write_run_blocks(folder: Path) -> list[Path]:
    """Write every `run:` block of every workflow to a script of its own.

    Args:
        folder: Where to put them.

    Returns:
        The scripts, each named after its workflow, job and step.
    """
    scripts = []
    for workflow in sorted(_WORKFLOWS.glob("*.yml")):
        jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
        for name, job in jobs.items():
            for number, step in enumerate(job.get("steps", [])):
                if "run" in step:
                    script = folder / f"{workflow.stem}-{name}-{number}.sh"
                    body = _GITHUB_EXPRESSION.sub("filled_in", step["run"])
                    script.write_text(
                        f"#!/bin/bash\n# shellcheck disable={_NOT_FOLLOWED}\n{body}",
                        encoding="utf-8",
                    )
                    scripts.append(script)
    return scripts


def _lint(scripts: list[Path]) -> subprocess.CompletedProcess[str]:
    """Run the pinned shellcheck hook over some scripts.

    Args:
        scripts: The scripts to read.

    Returns:
        The finished run, whose output names each finding.
    """
    resolver = ["bash", "scripts/toolchain-env.sh", "--print-tool", "pre-commit"]
    tool = subprocess.run(
        resolver, cwd=_REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    return subprocess.run(
        [tool, "run", "shellcheck", "--files", *map(str, scripts)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_every_workflow_run_block_passes_shellcheck(tmp_path: Path) -> None:
    """No quoting or word-splitting fault hides inside a workflow."""
    scripts = _write_run_blocks(tmp_path)

    result = _lint(scripts)

    assert scripts, "no `run:` block was found, so nothing was checked"
    assert result.returncode == 0, result.stdout


def test_the_lint_sees_a_missing_quote(tmp_path: Path) -> None:
    """The check above can fail: the same hook refuses an unquoted name."""
    script = tmp_path / "unquoted.sh"
    script.write_text("#!/bin/bash\necho hello > $GITHUB_OUTPUT\n", encoding="utf-8")

    result = _lint([script])

    assert result.returncode != 0
    assert "SC2086" in result.stdout
