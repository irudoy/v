#!/bin/sh
set -eu

tool_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo_root=$(CDPATH='' cd -- "$tool_dir/../.." && pwd)
image_name=${VQ_SH_ELF_IMAGE:-vq-sh-elf-run:16.3}

DOCKER_CONTEXT=default
export DOCKER_CONTEXT
unset DOCKER_HOST

if [ "${VQ_SH_ELF_SKIP_BUILD:-0}" != "1" ]; then
    inputs_label=$(PYTHONSAFEPATH=1 PYTHONPATH="$repo_root${PYTHONPATH:+:$PYTHONPATH}" python3 -m tools.sh_elf_run.image_inputs)
    docker build --tag "$image_name" --label "$inputs_label" "$tool_dir"
fi
# Resolve the tag once: a stale or unlabeled image refuses before execution,
# and the container runs from the verified image ID.
image_id=$(PYTHONSAFEPATH=1 PYTHONPATH="$repo_root${PYTHONPATH:+:$PYTHONPATH}" python3 -m tools.sh_elf_run.docker_lifecycle --identify --image "$image_name")
# Generated sources and bytecode caches belong to the invoking user.
docker run --rm \
    --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$repo_root,dst=/workspace" \
    --entrypoint python3 \
    "$image_id" \
    -m tools.sh_elf_run.generate_runtime_targets "$@"
