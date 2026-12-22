# Ripple

Find out whose code your Python library change will break, **before** you release it.

Ripple finds popular projects that depend on your library, runs their own tests against your current release and then against your change, and reports only what your change broke.

```
$ ripple check werkzeug==3.0.0 --baseline 2.3.7 --as-of 2023-09-29 --python 3.11 \
    --dependents flask-login,flask,flask-jwt-extended

Breaks 1 of 3 tested projects
  flask-login: 1 failure, likely because url_decode was removed (werkzeug/urls.py:1077)
```

That is a replay of a real release, using the projects as they were the day before it came out.

The same release against its most downloaded dependents took about 11 minutes on a laptop:

| Result | Projects | Tests compared |
|---|---|---|
| Breaks | flask-login | 98 passed before; its test file no longer imports |
| No breakage found | flask, tensorboard, moto, functions-framework, jupyterlab-server, sendgrid, flask-cors | 1,588 |
| Unclear: 3 failures did not repeat | locust | 257 |
| Not affected: their requirements rule out both versions | google-cloud-aiplatform, dash | |
| Could not test | schemathesis | |

## Install

You need Python 3.11 or newer, and Docker running.

```
git clone https://github.com/eren-8/ripple-check
cd ripple-check
pip install -e .
```

## Use

```
cd my-library
ripple check                        # your folder against your latest PyPI release
ripple check --top 30 --workers 4   # test more projects
ripple check --dependents flask,mine=https://github.com/me/mine
ripple check click==8.2.0 --baseline 8.1.8 --as-of 2025-05-09   # replay a past release
ripple dashboard                    # see past and running checks in your browser
ripple clean                        # remove Ripple's Docker images
```

Results go to `ripple-report/`, as `report.html`, `report.md` and `report.json`. The exit code is 0 if nothing broke, 1 if something did, and 2 if nothing could be tested.

Useful limits: `--test-timeout` (each test run, 300 seconds), `--test-limit` (one test, 10 seconds) and `--setup-timeout` (installing a project, 420 seconds).

## GitHub Action

This checks every pull request and puts the result on the job's summary page. For a fixed version, replace `main` with a release or commit.

```yaml
name: Ripple
on: pull_request
permissions:
  contents: read
jobs:
  ripple:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: eren-8/ripple-check@main
        with:
          top: 10
          fail-on-break: false
```

All settings are listed in [action.yml](https://github.com/eren-8/ripple-check/blob/main/action.yml). A mistake in the settings always fails the job, even with `fail-on-break: false`.

## Dashboard

`ripple dashboard` opens at http://localhost:8765 and lists every run saved in `ripple-report/`. A check that is still running updates by itself. It only reads files, and only your own computer can reach it.

## How it works

1. **Discover.** [ecosyste.ms](https://ecosyste.ms) lists the projects that depend on your package, most downloaded first.
2. **Prepare.** Each project is cloned and installed in its own container, then saved so the next run can skip this step. If its requirements rule out both versions, it is marked "not affected" and the next project takes its place.
3. **Compare.** The project's tests run with both versions. Every other package stays the same. For suites over 1,500 tests, only the files that use your library run.
4. **Confirm.** New failures are run again with both versions. Failures that don't repeat are set aside as flaky.
5. **Explain.** Ripple compares the two versions function by function and matches the changes to the error and traceback.

When a project does not install or start, Ripple tries to repair it:

- Files made by a special build (protobuf code, version files) are copied from the project's published release.
- Packages that are missing are installed, but only if the project itself mentions them.
- If one test dependency cannot be installed, the rest still are.

## Safety

Ripple runs other people's code, so that code only runs in Docker. Containers get no folders from your computer, no Linux capabilities, and limits on memory, CPU and processes. The network is removed before tests run.

Installing a project does need the network, and install scripts can run code at that point. Docker is a strong barrier but not a perfect one, so for extra safety use a separate machine or CI. `.env` files are never copied from your library, but other secrets in its folder would be.

## Limits

- Python only, and only projects that use pytest from the top of their repository.
- A suite that hits the time limit is only partly compared. The report says so.
- Tests that need the internet, a database or special system packages can't pass, so they are not compared.
- "No breakage found" means the project's tests still pass. It can't see what those tests don't cover.
- The likely cause is a hint. The report says how it was found and how confident it is.

## Code tour

Read the files in this order:

| File | What it does |
|---|---|
| `cli.py` | Reads the command and runs projects in parallel |
| `discovery.py` | Finds dependent projects |
| `docker.py` | Builds images and runs locked-down containers |
| `container/harness.py` | Installs one project and runs its tests, inside the container |
| `container/ripple_plugin.py` | Pytest plugin that saves each result as it happens |
| `runner.py` | The steps for one project, from install to verdict |
| `compare.py` | Decides which failures the change really caused |
| `blame.py` | Links a failure to the changed code |
| `report.py` | Writes the HTML, Markdown and JSON reports |
| `history.py` | Saves each run while it is going |
| `dashboard.py` | Serves the dashboard; its page is in `web/` (React and Astryx) |

## Develop

```
pip install -e ".[test]"
pytest
```

The dashboard is already built inside the package. To change it you need Node 22.13 or newer:

```
cd web
npm ci
npm run dev      # with "ripple dashboard" running in another terminal
npm run build    # updates src/ripple_check/web
```
