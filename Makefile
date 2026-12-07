# CS-6727 — iOS third-party AI disclosure audit
# One target per pipeline step. Requires GNU Make 3.81+ (macOS stock is fine).

PY311      ?= /opt/homebrew/bin/python3.11
VENV       ?= .venv
MITM_VENV  ?= .venv-mitm
PY         := $(VENV)/bin/python
PIP        := $(VENV)/bin/pip
PYTEST     := $(VENV)/bin/pytest
AUDIT      := $(PY) -m audit
SEED       ?= 20260915
PORT       ?= 8080
SCREEN_MIN ?= 5
SESSION_MIN ?= 20
DEST       ?= ../CS-6727-Project-public

export PYTHONPATH := src

# ANTHROPIC_API_KEY lives in .env (gitignored); see .env.example
-include .env
export ANTHROPIC_API_KEY

.DEFAULT_GOAL := help
.PHONY: help consent-classify env install lock doctor frame reflag prefilter screen-auto screen-dev screen-draft review screen-validate screening-template screening-import screening-check audit-rejected scope-options \
        sample substitute validate-rig validate-capture labels labels-validate \
        labels-worksheet policies policy-code policy-review policy-import coppa-review coppa-import fingerprints-check controls canary preflight capture capture-batch \
        pilot code code-static recode static-scan report public test lint clean distclean tree \
        ipatool-instructions session-check pilot-select pilot-report verify-codebook status groundtruth-select groundtruth-drop groundtruth-report

# ---------------------------------------------------------------------------
help:  ## Show this help
	@echo ""
	@echo "  CS-6727 iOS third-party AI disclosure audit"
	@echo "  ------------------------------------------------------------------"
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "  Vars: SEED=$(SEED)  PORT=$(PORT)  APP=<APP-07>"
	@echo ""

# --- Phase 0: environment ---------------------------------------------------
env:  ## Create the Python 3.11 virtualenvs (.venv, and .venv-mitm for capture)
	$(PY311) -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PY311) -m venv $(MITM_VENV)
	$(MITM_VENV)/bin/pip install --upgrade pip

install: env  ## Install dependencies from requirements.txt and requirements-mitm.txt
	$(PIP) install -r requirements.txt
	$(MITM_VENV)/bin/pip install -r requirements-mitm.txt

lock:  ## Freeze both environments to requirements-lock.txt and requirements-mitm-lock.txt
	$(PIP) freeze > requirements-lock.txt
	$(MITM_VENV)/bin/pip freeze > requirements-mitm-lock.txt
	@echo "wrote requirements-lock.txt and requirements-mitm-lock.txt"

doctor:  ## Preflight the measurement rig (mitmproxy, CA, gitignore, configs)
	$(AUDIT).doctor --port $(PORT)

# --- Phase 2: frame and sample ---------------------------------------------
frame:  ## Build the sampling frame (iTunes Search + per-genre charts + lookup)
	$(AUDIT).frame build

prefilter:  ## Sort the screening subsample into auto_include / ambiguous / auto_exclude (no network)
	$(AUDIT).screen prefilter

screen-auto:  ## Fetch product pages and LLM-screen what the pre-filter didn't settle [LIMIT=5]
	$(AUDIT).screen auto $(if $(LIMIT),--limit $(LIMIT))

screen-dev:  ## Prompt development: classify 30 frame apps outside the subsample with the current prompt
	$(AUDIT).screen dev

screen-draft:  ## A second model drafts the worksheet rows; I check each and set confirmed=yes
	$(AUDIT).screen draft

review:  ## Local page for confirming drafted worksheet rows (http://127.0.0.1:8765)
	$(AUDIT).review

screen-validate:  ## Blind draw of 40 LLM decisions for hand screening; re-run to score them
	$(AUDIT).screen validate

reflag:  ## Re-apply revised keywords, keep every decision, supplement the subsample: make reflag SEED=… COMMIT=…
	$(AUDIT).frame reflag --seed $(SEED) --keywords-commit $(COMMIT)

screening-import:  ## Validate private/screening_worksheet.csv and copy filled rows into screening.csv
	$(AUDIT).frame import-worksheet

audit-rejected:  ## False-negative audit: draw 30 auto-rejected apps, then score once screened
	$(AUDIT).rejected --seed $(SEED)

screening-check:  ## Validate your manual confirmations in data/frame/screening.csv
	$(AUDIT).frame check-screening

scope-options:  ## Compare n=60 vs n=40: make scope-options SCREEN_MIN=5 SESSION_MIN=45 [ELIGIBILITY=0.6]
	$(AUDIT).scope --screen-minutes $(SCREEN_MIN) --session-minutes $(SESSION_MIN) \
	  $(if $(ELIGIBILITY),--eligibility $(ELIGIBILITY))

sample:  ## Draw 40 + 15 reserve by stratified random sampling (SEED=$(SEED))
	$(AUDIT).sample draw --seed $(SEED)

substitute:  ## Swap an untestable app for a reserve: make substitute APP=APP-07 REASON="pinned"
	$(AUDIT).sample substitute --app "$(APP)" --reason "$(REASON)"

validate-rig:  ## GO/NO-GO part 1: local loopback TLS interception, no phone needed
	$(AUDIT).doctor --port $(PORT) --loopback-only

validate-capture:  ## GO/NO-GO part 2: two known-direct apps on the phone
	$(AUDIT).pilot validate-capture --port $(PORT)

# --- Phase 3: labels, fingerprints, classifier ------------------------------
labels:  ## Scrape App Store Privacy Labels (cached, rate-limited)
	$(AUDIT).labels scrape

labels-validate:  ## Validate recorded labels against Apple's controlled vocabulary
	$(AUDIT).labels validate

labels-worksheet:  ## Emit the manual-entry CSV for apps the scraper could not resolve
	$(AUDIT).labels worksheet

policies:  ## Archive each sampled app's privacy policy into private/policies [APP=APP-16 URL=...]
	$(AUDIT).policy fetch $(if $(APP),--app "$(APP)") $(if $(URL),--url "$(URL)")

policy-code:  ## LLM-code the archived policies for AI disclosure; writes the private worksheet
	$(AUDIT).policy code

policy-review:  ## Local page for confirming each policy coding (127.0.0.1:8766)
	$(AUDIT).policy_review

policy-import:  ## Copy confirmed rows of private/policy_worksheet.csv into policy_codes.csv
	$(AUDIT).policy import

coppa-review:  ## Local page for my COPPA determination of each sampled candidate (127.0.0.1:8767)
	$(AUDIT).coppa serve

coppa-import:  ## Copy my COPPA determinations into data/sample/coppa_review.csv
	$(AUDIT).coppa import

fingerprints-check:  ## Report unverified entries in config/fingerprints.yaml
	$(AUDIT).classify check

controls:  ## False-positive check: ai_inference hits in non-AI control sessions
	$(AUDIT).classify controls

# --- Phase 4: capture -------------------------------------------------------
canary:  ## Generate and log this app's canary string: make canary APP=APP-07
	$(AUDIT).session canary --app "$(APP)"

preflight:  ## Check proxy, CA trust, canary, capture dir and sample membership: make preflight APP=APP-07
	@test -n "$(APP)" || (echo "usage: make preflight APP=APP-07"; exit 2)
	$(AUDIT).preflight --app "$(APP)" --port $(PORT)

capture:  ## Run one logged session (starts mitmdump, walks the script): make capture APP=APP-07 [FORCE=1]
	@test -n "$(APP)" || (echo "usage: make capture APP=APP-07"; exit 2)
	$(AUDIT).pilot one --app "$(APP)" --port $(PORT) $(if $(FORCE),--force)

capture-batch:  ## Walk the sample, skipping done apps; resumable: make capture-batch [LIMIT=5]
	$(AUDIT).pilot batch --port $(PORT) $(if $(LIMIT),--limit $(LIMIT))

consent-classify:  ## Classify each archived AI consent screen from its screenshot
	$(AUDIT).pilot consent-classify

session-check:  ## One session (APP=APP-07), or done/partial/not-started for every app
	$(AUDIT).session check --app "$(APP)"

groundtruth-select:  ## Draw the 10-app device subset from the scanned sample (seeded, drawn once)
	$(AUDIT).groundtruth select

groundtruth-drop:  ## Drop a subset app with no replacement: make groundtruth-drop APP=APP-15 REASON="..."
	$(AUDIT).pilot drop --app "$(APP)" --reason "$(REASON)"

groundtruth-report:  ## Static prediction vs observed tier across the subset -> agreement.json
	$(AUDIT).groundtruth report

# --- Phase 5: pilot and coding ---------------------------------------------
pilot:  ## Run the 5-app pilot end to end and write the pilot report
	$(AUDIT).pilot run --port $(PORT)

pilot-select:  ## Show which 5 apps the pilot would use, and why
	$(AUDIT).pilot select

pilot-report:  ## Regenerate outputs/pilot_report.md and the scoping decision
	$(AUDIT).pilot report

verify-codebook:  ## Assert the codebook's worked examples still reproduce
	$(AUDIT).coder verify

code:  ## Apply the codebook to session summaries + labels -> codes.csv
	$(AUDIT).coder code

code-static:  ## Static disclosure comparison (manifest vs label vs AI SDK) -> static_codes.csv
	$(AUDIT).coder static

recode:  ## Blind re-serve of a 15-app subsample for intracoder consistency
	$(AUDIT).coder recode --seed $(SEED)

# --- Phase 6: static scan and report ---------------------------------------
static-scan:  ## Inspect readable IPA resources (no decryption; see docs)
	$(AUDIT).static_scan run

ipatool-instructions:  ## Print the ipatool commands for you to run yourself
	$(AUDIT).static_scan instructions

status:  ## One screen: how many of N are done at each pipeline stage
	$(AUDIT).status

report:  ## Regenerate outputs/numbers.md from data files (no hardcoded figures)
	$(AUDIT).report build

public:  ## Build the public copy in DEST, minus the columns that look an app up on the App Store
	$(AUDIT).publish --dest "$(DEST)"

# --- meta -------------------------------------------------------------------
test:  ## Run the test suite
	$(PYTEST) -q

tree:  ## Show the tracked file tree
	@git ls-files | sed 's|[^/]*/|  |g'

clean:  ## Remove caches and build artefacts (keeps data/, private/, captures/)
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache .mypy_cache

distclean: clean  ## Also remove the virtualenvs
	rm -rf $(VENV) $(MITM_VENV)
