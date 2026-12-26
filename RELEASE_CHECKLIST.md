# Release checklist

Target release tag: `v0.1.0`. Python package version: `0.1.0`.
Record each check's revision in [docs/STATUS.md](docs/STATUS.md), and repeat the gates
on the `main` revision that gets the tag.

## Automated gates

- [ ] `uv sync --locked --python 3.11`
- [ ] `uv lock --check`
- [ ] `uv run --locked --python 3.11 black --check src tests`
- [ ] `uv run --locked --python 3.11 isort --check-only src tests`
- [ ] `uv run --locked --python 3.11 pylint src/ctrfcat`
- [ ] `uv run --locked --python 3.11 python -m unittest discover -s tests -v`
- [ ] `git diff --check`
- [ ] CI green on Linux x86-64, Linux ARM64, macOS, and Windows with Python 3.11–3.14.
- [ ] Build wheel and sdist with `uv build`.
- [ ] Smoke-test each distribution in an isolated environment, outside the checkout:
  `uv run --python 3.11 --isolated --no-project --with dist/ARTIFACT tests/smoke_test.py`.

## Manual release checks

- [ ] Work through the [hardware checklist](docs/HARDWARE_CHECKLIST.md) with a
  YARD Stick One. At least *First contact*, *Receiving*, and *Transmitting* must pass
  before the first release.
- [ ] Remove the notes about missing hardware tests from [README.md](README.md) and
  [CHANGELOG.md](CHANGELOG.md), or say what is still open.
- [ ] Run the TUI in a real terminal; check completion, live packets and spectrum,
  scrolling, confirmations, F8, and exit.
- [ ] Run the web UI in a browser; check the same.
- [ ] Review README commands and changelog against the intended release.
- [ ] If RfCat has a new release, run the tests with it. A failure in
  `tests/test_rfcat_issues.py` means that a defect is fixed, and that the entry in
  [docs/RFCAT_ISSUES.md](docs/RFCAT_ISSUES.md) and the workaround need a look.
- [ ] Publish only after release approval; creating and pushing a version tag triggers
  the publishing workflow.

## GitHub and PyPI release setup

- [ ] Create a `pypi` environment in this repository's GitHub settings.
- [ ] Add a trusted publisher for `ctrfcat` on PyPI that names this repository, the
  workflow `publish.yml`, and the environment `pypi`. For the first release, PyPI calls
  it a pending publisher.
- [ ] Replace `unreleased` in the changelog heading `## [0.1.0]` with the date. A
  missing version section stops the workflow before anything is published.
- [ ] Inspect the wheel and sdist metadata, README, license, and dependencies.
- [ ] After release approval, create and push the annotated tag on the validated
  `main` revision:

  ```bash
  git tag -a v0.1.0 -m "ctrfcat 0.1.0"
  git push origin v0.1.0
  ```

- [ ] Watch metadata validation, all 16 combinations of system and Python, quality
  checks, artifact smoke tests, attestation, and publication complete.
- [ ] Confirm the GitHub release with its notes and files, and both distributions with
  attestations on PyPI. Install `ctrfcat==0.1.0` in a new environment and start a
  dongle with it.
- [ ] Remove README's note about the checkout installation after publication.
- [ ] Never reuse an already published version; fix and increment it instead.
