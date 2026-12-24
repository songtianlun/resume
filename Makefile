SRC_DIR := src
BUILD_DIR := build
CACHE_DIR := $(BUILD_DIR)/.cache
DIST_DIR := dist
MAIN_TEX := resume.tex
OUTPUT_PDF := $(DIST_DIR)/resume.pdf
DOCKER_IMAGE := ghcr.io/xu-cheng/texlive-alpine:latest

PORT ?= 8080
HOST ?= 127.0.0.1
ENGINE ?= auto

LATEXMK_FLAGS := -xelatex -interaction=nonstopmode -halt-on-error -file-line-error

.PHONY: all pdf docker dev clean help

all: pdf

pdf: ## Compile resume locally using installed latexmk + xelatex
	@mkdir -p $(BUILD_DIR) $(DIST_DIR)
	cd $(SRC_DIR) && latexmk $(LATEXMK_FLAGS) -outdir=../$(BUILD_DIR) $(MAIN_TEX)
	@cp $(BUILD_DIR)/resume.pdf $(OUTPUT_PDF)
	@echo "Built $(OUTPUT_PDF)"

docker: ## Compile resume using the same TeX Live Docker image as CI
	@mkdir -p $(BUILD_DIR) $(CACHE_DIR) $(DIST_DIR)
	docker run --rm \
		-u $$(id -u):$$(id -g) \
		-e HOME=/tmp \
		-e XDG_CACHE_HOME=/work/$(CACHE_DIR) \
		-v "$(CURDIR):/work" \
		-w /work/$(SRC_DIR) \
		$(DOCKER_IMAGE) \
		latexmk $(LATEXMK_FLAGS) -outdir=../$(BUILD_DIR) $(MAIN_TEX)
	@cp $(BUILD_DIR)/resume.pdf $(OUTPUT_PDF)
	@echo "Built $(OUTPUT_PDF)"

dev: ## Start live-reload dev server (watches src/ and auto-refreshes browser preview)
	python3 scripts/dev.py --host $(HOST) --port $(PORT) --engine $(ENGINE)

clean: ## Remove intermediate build files and generated PDFs
	rm -rf $(BUILD_DIR) $(DIST_DIR)
	rm -f $(SRC_DIR)/*.aux $(SRC_DIR)/*.fdb_latexmk $(SRC_DIR)/*.fls \
		$(SRC_DIR)/*.log $(SRC_DIR)/*.out $(SRC_DIR)/*.synctex.gz \
		$(SRC_DIR)/*.xdv $(SRC_DIR)/*.pdf

help: ## Show available make targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
