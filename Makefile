.PHONY: default uv-sync clean-pyspark generate-pyspark check check-namespace test-all test test-only doclint doclint-only doctest doctest-only mypy mypy-only lint-only format update-baselines changelog

TESTMON ?= --testmon

# testmon records per-test coverage contexts, which coverage's sys.monitoring
# core (the default on Python 3.14) does not support; coverage warns, and
# `-W error` turns the warning into an INTERNALERROR. ctrace is the default
# core on 3.11-3.13, so this changes nothing there.
export COVERAGE_CORE ?= ctrace

default: test-all

install: uv-sync generate-pyspark

uv-sync:
	@output=$$(uv sync --all-packages --all-extras 2>&1) || { echo "$$output" >&2; exit 1; }

PYSPARK_EXPRESSIONS := packages/overture-schema-pyspark/src/overture/schema/pyspark/expressions/generated
PYSPARK_GENERATED_TESTS := packages/overture-schema-pyspark/tests/generated

clean-pyspark:
	@rm -rf $(PYSPARK_EXPRESSIONS) $(PYSPARK_GENERATED_TESTS)

generate-pyspark: uv-sync clean-pyspark
	@uv run overture-codegen generate --format pyspark \
		--output-dir $(PYSPARK_EXPRESSIONS) \
		--test-output-dir $(PYSPARK_GENERATED_TESTS)
	@uv run ruff check --fix --quiet $(PYSPARK_EXPRESSIONS) $(PYSPARK_GENERATED_TESTS)
	@uv run ruff format --quiet $(PYSPARK_EXPRESSIONS) $(PYSPARK_GENERATED_TESTS)

check: uv-sync generate-pyspark
	@$(MAKE) -j test-only doclint-only doctest-only lint-only mypy-only check-namespace

# Guard the PEP 420 namespace roots. overture/ and overture/schema/ are
# implicit namespace packages -- no __init__.py -- so every workspace package
# contributes its own leaf under the shared namespace. An __init__.py at either
# root turns that package into a regular package that shadows every other
# distribution's contribution at import time. -path patterns (not shell globs)
# keep this shell-independent and match only the two roots, never the leaves.
check-namespace:
	@found=$$(find packages -type f -path '*/src/overture/__init__.py' \
	              -o -type f -path '*/src/overture/schema/__init__.py'); \
	if [ -n "$$found" ]; then \
		echo "ERROR: __init__.py at PEP 420 namespace root(s) -- delete these:" >&2; \
		echo "$$found" >&2; \
		echo "overture/ and overture/schema/ must stay implicit namespace packages." >&2; \
		exit 1; \
	fi

# test-all is the unconditional full run -- testmon-independent, unlike the
# incremental test/test-only targets -- so data-only changes (golden JSON,
# [[examples]]) that testmon cannot see still get exercised. It regenerates
# the PySpark output first: that tree is no longer tracked in git, so the
# generated conformance tests only exist once generation has run.
test-all: uv-sync generate-pyspark
	@uv run pytest -W error packages/ tests/ .github/scripts/

test: uv-sync
	@uv run pytest -W error $(TESTMON) packages/ tests/ .github/scripts/ -x -q --tb=short

test-only:
	@uv run pytest -W error $(TESTMON) packages/ tests/ .github/scripts/ -x -q --tb=short

coverage: uv-sync
	@uv run pytest packages/ --cov overture.schema --cov-report=term --cov-report=html && open htmlcov/index.html

# pydoclint compares docstrings with signatures; [tool.pydoclint] in
# pyproject.toml has the rules. It skips a docstring with no numpy section,
# so a Google-style `Args:` heading passes it; the git grep catches those.
# git grep exits 1 for no match, 0 for a match, >1 on error: only 1 passes.
doclint: uv-sync doclint-only

doclint-only:
	@uv run pydoclint --quiet packages/ tests/ scripts/
	@git grep -nE '^[[:space:]]+(Args|Arguments|Returns|Raises|Yields):[[:space:]]*$$' -- '*.py'; \
		test $$? -eq 1 || { echo "Google-style docstring sections above; use numpydoc" >&2; exit 1; }

doctest: uv-sync doctest-only

doctest-only:
	@# $$ escapes $ for make - sed needs literal $ for end-of-line anchor
	@find packages/*/src -name "*.py" -type f \
		| sed 's|^packages/[^/]*/src/||' \
		| sed 's|/|.|g' \
		| sed 's|\.py$$||' \
		| sed 's|\.__init__$$||' \
		| sed '/\.__.*__$$/d' \
		| sort -u \
		| xargs uv run python -c 'import doctest, importlib, sys; sys.exit(any(doctest.testmod(importlib.import_module(m)).failed for m in sys.argv[1:]))'

# mypy type checking with namespace package support
mypy: uv-sync mypy-only

mypy-only:
	@# $$ escapes $ for make - sed replaces the -theme- infix (packages were
	@# renamed overture-schema-<t>-theme -> overture-schema-theme-<t>) so the
	@# derived mypy module stays overture.schema.<t>
	@find packages -maxdepth 1 -type d -name "overture-schema*" \
		| sort \
		| sed 's|-theme-|-|' \
		| tr - . \
		| sed 's|^packages/|-p |' \
		| xargs uv run mypy --no-error-summary
	@for d in packages/*/tests tests scripts; do find "$$d" -name "*.py" | sort | xargs uv run mypy --no-error-summary || exit 1; done

lint-only:
	@uv run ruff check -q packages/ tests/ scripts/ .github/scripts/
	@uv run ruff format --check packages/ tests/ scripts/ .github/scripts/
	@# Python embedded in Markdown -- keeps documented snippets in the
	@# same style as the code they describe.
	@git ls-files -z '*.md' | xargs -0 --no-run-if-empty uv run ruff format -q --check

# The fixing counterpart to lint-only: what to run when that gate fires.
format:
	@uv run ruff check -q --fix packages/ tests/ scripts/ .github/scripts/
	@uv run ruff format -q packages/ tests/ scripts/ .github/scripts/
	@git ls-files -z '*.md' | xargs -0 --no-run-if-empty uv run ruff format -q

update-baselines:
	@uv run pytest --update-baselines -m baseline -q packages/

# Fold changelog.d/ fragments into CHANGELOG.md -- the release-time step in
# docs/versioning.md. Each package with fragments is built at the version in
# its own pyproject.toml, which is the version scripts/infer_versions.py
# inferred and the bump commit set. PACKAGE=<dir under packages/> restricts
# the build to that package. towncrier takes the version from the command line
# (the shared config has none) and consumes the fragments, so a package whose
# CHANGELOG.md already has a section for its version is refused: a build would
# add a second one. SKIP_RELEASED=1 leaves such a package and its fragments
# unbuilt instead, and succeeds when every package with fragments is one. DATE
# defaults to today. Each fragment's paragraphs are
# joined onto one line first, so a wrapped fragment and an unwrapped one render
# alike in the release notes.
changelog:
	@builds=; refused=; skipped=; \
	for d in packages/$(if $(PACKAGE),$(PACKAGE),*)/; do \
		d=$${d%/}; \
		test -f "$$d/pyproject.toml" || { echo "ERROR: no package at $$d" >&2; exit 1; }; \
		v=$$(sed -n 's/^version = "\(.*\)"$$/\1/p' "$$d/pyproject.toml" | head -n 1); \
		test -n "$$v" || { echo "ERROR: no version in $$d/pyproject.toml" >&2; exit 1; }; \
		[ -n "$$(ls -A "$$d/changelog.d" 2>/dev/null | grep -vFx README.md)" ] || continue; \
		if grep -qs "^## \[$$v\]" "$$d/CHANGELOG.md"; then \
			if [ -n "$(SKIP_RELEASED)" ]; then \
				echo "Skipping $$d: $$d/CHANGELOG.md already has a ## [$$v] section; its fragments stay"; \
				skipped=1; \
				continue; \
			fi; \
			echo "ERROR: $$d/CHANGELOG.md already has a ## [$$v] section" >&2; \
			refused=1; \
		fi; \
		builds="$$builds $$d=$$v"; \
	done; \
	if [ -n "$$refused" ]; then \
		echo "Nothing was built. Run 'uv run --script scripts/infer_versions.py --apply' first, or raise the version in pyproject.toml. While a package is held at a released version, build the others one at a time with PACKAGE=<package>." >&2; \
		exit 1; \
	fi; \
	test -n "$$builds$$skipped" || { echo "ERROR: no package $(if $(PACKAGE),$(PACKAGE) ,)has changelog fragments" >&2; exit 1; }; \
	for build in $$builds; do \
		d=$${build%=*}; v=$${build#*=}; \
		uv run python scripts/unwrap_fragments.py "$$d/changelog.d" || exit 1; \
		uv run towncrier build --config pyproject.toml --dir "$$d" --version "$$v" --yes $(if $(DATE),--date $(DATE)) || exit 1; \
	done
