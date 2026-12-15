UI_SOURCES := $(wildcard ui/src/*) ui/index.html ui/vite.config.ts ui/package.json
UI_BUNDLE  := build/ui/index.html

DEPLOYABLE := crs/semgrep.yaml

MANIFESTS := build/manifests/schema.json \
             build/manifests/semgrep-api.json \
             build/manifests/semgrep.json

.PHONY: all crs image clean build/manifests/schema.json build/manifests/semgrep-api.json build/manifests/semgrep.json

all: crs image

crs: $(DEPLOYABLE)

$(UI_BUNDLE): $(UI_SOURCES)
	npm --prefix ui install
	npm --prefix ui run build

build/manifests/schema.json: schema/schema.sql manifests/schema.json Makefile
	$(if $(PROJECT),,$(error PROJECT is required: make crs PROJECT=<project>))
	mkdir -p $(dir $@)
	jq --rawfile sql $< --arg project $(PROJECT) '.spec.migrations[0].sql = $$sql | .spec.databaseRef.name = $$project' manifests/schema.json > $@

build/manifests/semgrep-api.json: functions/semgrep-api/index.ts manifests/semgrep-api.json Makefile
	$(if $(PROJECT),,$(error PROJECT is required: make crs PROJECT=<project>))
	mkdir -p $(dir $@)
	jq --rawfile src $< --arg project $(PROJECT) '.spec.source["index.ts"] = $$src | .spec.projectRef = $$project' manifests/semgrep-api.json > $@

build/manifests/semgrep.json: manifests/semgrep.json Makefile
	$(if $(PROJECT),,$(error PROJECT is required: make crs PROJECT=<project>))
	mkdir -p $(dir $@)
	jq --arg project $(PROJECT) '.spec.template.spec.containers[0].env |= (.[0].value = "http://\($$project)-envoy:8000" | .[1].valueFrom.secretKeyRef.name = "\($$project)-jwt" | .[2].valueFrom.secretKeyRef.name = "\($$project)-jwt" | .[3].valueFrom.secretKeyRef.name = "\($$project)-functions-env")' $< > $@

IMG ?= semgrep:latest
PROJECT ?=

image: $(UI_BUNDLE)
	cp $(UI_BUNDLE) generator/index.html
	docker build -t $(IMG) generator

$(DEPLOYABLE): $(MANIFESTS)
	mkdir -p crs
	{ cat build/manifests/schema.json; \
	  printf -- '---\n'; cat build/manifests/semgrep-api.json; \
	  printf -- '---\n'; cat build/manifests/semgrep.json; } > $@

clean:
	rm -rf build crs ui/node_modules generator/index.html
