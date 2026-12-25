#!/bin/sh
set -eu

tool_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo_root=$(CDPATH='' cd -- "$tool_dir/../.." && pwd)
image_name=${VQ_SH_ELF_IMAGE:-vq-sh-elf-run:16.3}
stock_timeout=${VQ_SH_ELF_STOCK_TIMEOUT_SECONDS-120}
case "$stock_timeout" in
    120|240) ;;
    *) echo "VQ_SH_ELF_STOCK_TIMEOUT_SECONDS must be 120 or 240" >&2; exit 2 ;;
esac

# Use the standard local Docker context independently of the caller's active
# context.
DOCKER_CONTEXT=default
export DOCKER_CONTEXT
unset DOCKER_HOST

if [ "${VQ_SH_ELF_SKIP_BUILD:-0}" = "1" ]; then
    PYTHONSAFEPATH=1 PYTHONPATH="$repo_root${PYTHONPATH:+:$PYTHONPATH}" \
        python3 -m tools.sh_elf_run.docker_lifecycle --image "$image_name" \
        --stock-timeout "$stock_timeout" --skip-build -- "$@"
else
    PYTHONSAFEPATH=1 PYTHONPATH="$repo_root${PYTHONPATH:+:$PYTHONPATH}" \
        python3 -m tools.sh_elf_run.docker_lifecycle --image "$image_name" \
        --stock-timeout "$stock_timeout" -- "$@"
fi
