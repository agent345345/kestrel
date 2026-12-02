VERSION := $(shell cat VERSION)
PYTHON ?= python3
ENGINE := $(CURDIR)/bin/kestrel-core
PROBE := $(CURDIR)/bin/kestrel-probe
TEST_ENV := KESTREL_ENGINE=$(ENGINE) KESTREL_PROBE=$(PROBE)

.PHONY: all check test demo completions man dist source-dist install clean verify

all: check test

check:
	$(PYTHON) -m py_compile kestrel/*.py scripts/*.py tools/*.py
	$(PYTHON) -m unittest discover -s tests -p 'test_*.py' -v

test:
	$(TEST_ENV) $(PYTHON) -m unittest discover -s tests -p 'test_*.py'

verify:
	./engine/verify.sh

demo:
	./examples/make-demo.sh
	./bin/kestrel recipe examples/recipes/web-delivery.json --no-color

completions:
	mkdir -p completions
	./bin/kestrel completion bash > completions/kestrel.bash
	./bin/kestrel completion zsh  > completions/_kestrel
	./bin/kestrel completion fish > completions/kestrel.fish

man:
	@groff -mandoc -Tutf8 man/kestrel.1 >/dev/null && echo "man page OK"

dist: check completions man
	./scripts/build-release.sh

source-dist:
	./scripts/build-source-bundle.sh

install:
	./install.sh

clean:
	rm -rf .tmp dist build *.egg-info
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
	rm -rf examples/recipes/out examples/demo.mp4
