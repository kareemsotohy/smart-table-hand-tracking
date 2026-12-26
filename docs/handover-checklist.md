# Handover checklist (for us, before sending v1.0.0)

Tick every box before the package goes to the game team.

## Code and tests

- [ ] The handover pull request is merged into `main`.
- [ ] GitHub Actions is green on `main`: both jobs, `pytest` and `browser-tests`.
- [ ] Locally, on `main`, all green:
      - [ ] `.venv\Scripts\python.exe -m pytest`
      - [ ] `.venv\Scripts\python.exe -m pytest adapter/tests`
      - [ ] `.venv\Scripts\python.exe scripts\download_model.py --check`
- [ ] `git status` is clean and `git ls-files` shows no videos, images of
      people, game files, reports or secrets (camera passwords).
- [ ] `config.yaml` has no real camera password in `source`.

## Release

- [ ] Tag `v1.0.0` created on the merge commit and pushed.
- [ ] GitHub release `v1.0.0` created, with the zip attached
      (`smart-table-hand-tracking-v1.0.0.zip`) and the CHANGELOG text.
- [ ] The repository is private: send the zip itself, or give the game team
      access to the repository (or make it public) before sending a link.
- [ ] The zip contains `models/hand_landmarker.task` (check its size: 7.8 MB)
      and no `.venv`, `recordings/` media, `adapter/reports/` or `__pycache__`.

## Clean-room test of the package

- [ ] Download the zip from the release page onto a computer (or a new empty
      folder) where the project was never installed.
- [ ] Unzip it and follow the README "Quick start" from step 1, exactly as
      written, without using anything from our own folders.
- [ ] `start_table.bat` shows every check OK.
- [ ] The demo without a camera works (fake tracker and fake game, adapter
      demo page).
- [ ] The tracker runs with a webcam (or a video file) and the preview shows
      hand points.
- [ ] Any step that failed or was unclear is fixed in the docs, and a new
      release made if needed.

## Documents included and up to date

- [ ] [README.md](../README.md) quick start
- [ ] [integration-guide.md](integration-guide.md)
- [ ] [operator-guide.md](operator-guide.md)
- [ ] [status.md](status.md): numbers only from an evaluation report, or
      "not measured yet"
- [ ] [open-questions.md](open-questions.md): the open questions list is
      included and mentioned in the message to the game team
- [ ] [config-reference.md](config-reference.md),
      [architecture.md](architecture.md), [message-format.md](message-format.md)
- [ ] [CHANGELOG.md](../CHANGELOG.md), [LICENSE](../LICENSE),
      [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)

## Sending

- [ ] The message to the game team links the release, names
      `docs/integration-guide.md` (developers), `docs/operator-guide.md` (the
      person setting up the table) and `docs/open-questions.md` (please
      answer), and says plainly that nothing was tested on the real table or
      with children.
- [ ] Contact details for questions included (or a note that there is no
      further support).
