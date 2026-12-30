# Releasing

A release starts with a tag. GitHub builds and tests the packages, uploads them to TestPyPI, installs them from there, and then waits. Nothing goes to
PyPI until the owner approves the `pypi` environment on the run's page. No password or token is stored: PyPI trusts this repo's `release.yml`
([Trusted Publishing](https://docs.pypi.org/trusted-publishers/)).

## Once, before the first release

The order matters. On a private repo, GitHub's free, Pro and Team plans can't ask for an approval, so `release.yml` refuses to upload from one.

1. Decide on the name. A name on PyPI can't be reserved without uploading, and an uploaded version can never be replaced.
2. Make the repo public.
3. In the repo's Settings, Environments: make `testpypi`, and `pypi`. In `pypi`, turn on **Required reviewers** and add yourself. Leave "Prevent self-review" off if you also
   push the tag. For both, allow only tags that match `v*` under "Deployment branches and tags".
4. Make an account on <https://pypi.org> and another on <https://test.pypi.org>. They are separate. Turn on two-factor authentication on both, and save the recovery codes.
5. On both sites, open Publishing in the account's sidebar and add a pending publisher for GitHub:

   | Field | Value |
   |---|---|
   | PyPI project name | `parsersql` |
   | Owner | `nathacof` |
   | Repository name | `parsersql-python` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` on pypi.org, `testpypi` on test.pypi.org |

## Every release

1. Set `version` in `pyproject.toml`, and the date in `CHANGELOG.md`.
2. Run the local gate: `ruff check .`, `ruff format --check .`, `pytest`, the sanitizer build with both `fuzz` scripts, and `python -m build` with `twine check --strict dist/*`.
3. Push, and wait for CI. To build every package without uploading, run the Release workflow by hand on `main`.
4. `git tag v0.1.0 && git push origin v0.1.0`. The tag must match the version.
5. Try the package from TestPyPI. Then approve `pypi`, or reject it.

## When something is wrong

- **Before the approval:** reject it, fix it, and use the next version number. TestPyPI keeps the old one too.
- **After the upload:** yank the version on PyPI, which stops new installs but keeps pinned ones working, and release a fix. Don't delete it: its number can't be used again.
