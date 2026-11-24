#!/usr/bin/env bash
# Shared Compose invocation for hermes-orenda target scripts.
#
# Source this file; do not execute it. The base file alone is never valid on
# the target, so both files, the explicit project name and the hermes profile
# are always part of COMPOSE.
set -euo pipefail

WAI_ROOT="${WAI_ROOT:-/srv/webaccess-ai}"
WAI_PROJECT="${WAI_PROJECT:-webaccess-ai-hermes}"
COMPOSE=(
	docker compose
	--project-directory "$WAI_ROOT"
	--project-name "$WAI_PROJECT"
	-f "$WAI_ROOT/docker-compose.yml"
	-f "$WAI_ROOT/deploy/hermes/docker-compose.hermes.yml"
)
