# Releasing

`main` is always deployable but is not what the homelab runs. A **release** is a version tag;
only a release moves `ghcr.io/puco/voebb-gateway:latest`.

| Event | Image tags | GitHub |
|---|---|---|
| push to `main` | `:main`, `:sha-<short commit>` | - |
| tag `vX.Y.Z` | `:X.Y.Z`, `:X.Y`, `:latest` (and `:sha-…`) | a release named after the version, with that version's CHANGELOG section as notes |

Versions follow [SemVer](https://semver.org/). Below 1.0: a new feature or visible change is a
minor bump (0.2.0 → 0.3.0), a fix-only release a patch bump (0.2.0 → 0.2.1).

## Making a release

1. While working: add each notable change under `## [Unreleased]` in `CHANGELOG.md`
   (Added / Changed / Fixed / Removed). Write for the household and for whoever runs the
   container, not for the code: what can you do now that you couldn't before?
2. When cutting the release, rename that heading to `## [X.Y.Z] - YYYY-MM-DD`, put a
   `### <name of the release>` story paragraph or two on top (its first `###` heading becomes
   part of the GitHub release title), and add the compare link at the bottom.
3. Set `version = "X.Y.Z"` in `pyproject.toml`, run `uv lock`.
4. Check: `uv run pytest -q`, `uv run pytest -m ui`, `uv run ruff check .`. If the UI changed,
   re-create the screenshots (`scripts/demo.py` + `scripts/screenshots.py`, see WEB.md).
5. Commit (`Release X.Y.Z`), push `main`, wait for CI to be green.
6. Tag and push the tag:
   ```bash
   git tag -a vX.Y.Z -m "voebb-gateway X.Y.Z"
   git push origin vX.Y.Z
   ```
   CI checks that the tag, `pyproject.toml` and the CHANGELOG agree (`release-check`), builds
   and smoke-tests the image, pushes `:X.Y.Z` / `:X.Y` / `:latest`, then creates the GitHub
   release (`release` job).
7. Deploy: `docker compose pull && docker compose up -d` on the homelab (DEPLOYMENT.md §2).

## Rolling back

Point `image:` at the previous release (`ghcr.io/puco/voebb-gateway:0.1.0`) and
`docker compose up -d`. The database migrations only ever add columns, so an older release
runs on a newer `/data`.

## If something goes wrong

- `release-check` fails: fix the version or the CHANGELOG on `main`, delete the tag
  (`git push origin :refs/tags/vX.Y.Z`, `git tag -d vX.Y.Z`) and tag again. Nothing was
  published.
- The `release` job fails after the image was pushed: create the release by hand with
  `gh release create vX.Y.Z --notes-file <section>`; the image is already fine.
