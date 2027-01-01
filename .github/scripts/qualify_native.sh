#!/usr/bin/env bash
# Both processes use the exact image previously inspected by the native job.
set -euo pipefail

evidence="$RUNNER_TEMP/evidence"
image=$(cat "$evidence/image-id")
common=(--rm --network=none --cpus="$NEWPAT_NATIVE_QUALIFICATION_CPUS"
        --memory="${NEWPAT_NATIVE_QUALIFICATION_MEMORY_MIB}m"
        --mount "type=bind,source=$GITHUB_WORKSPACE,target=/qualification,readonly"
        --workdir /qualification --env PYTHONPATH=/opt/newpat/lib:/qualification/src
        --env NEWPAT_NATIVE_QUALIFICATION_CPUS --env NEWPAT_NATIVE_QUALIFICATION_MEMORY_MIB
        --env NEWPAT_NATIVE_OVERLAP_REPORT=/evidence/caller-overlap.json)

run_suite() {
    local directory=$1
    shift
    docker run "${common[@]}" --mount "type=bind,source=$directory,target=/evidence" "$@" \
        --entrypoint python3 "$image" /qualification/.github/scripts/check_native_r.py \
        --report /evidence/native-r.json 2>&1 | tee "$directory/native-r.log"
}

if [[ "$COMPARE_SAMTOOLS" == false ]]; then
    run_suite "$evidence"
    exit 0
fi
test "$COMPARE_SAMTOOLS" = true

# The 0.9.100 source digest comes from the Dockerfile before 70d9939.
# Compile offline against the already resolved candidate libraries. Neither
# the inputs nor this executable are part of the production image or upload.
work=$(mktemp -d "$RUNNER_TEMP/samtools.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir "$work/inputs" "$evidence/fingerprints" "$evidence/baseline" "$evidence/baseline/fingerprints"
curl --fail --silent --show-error --location --retry 3 --max-time 180 \
    https://github.com/samtools/samtools/releases/download/1.21/samtools-1.21.tar.bz2 -o "$work/source.tar.bz2"
printf '%s  %s\n' 05724b083a6b6f0305fcae5243a056cc36cf826309c3cb9347a6b89ee3fc5ada \
    "$work/source.tar.bz2" | sha256sum --check --strict -
docker run --rm --network=none --mount "type=bind,source=$work,target=/build" \
    --workdir /tmp --entrypoint bash "$image" -euc '
        mkdir src && cd src
        tar -xjf /build/source.tar.bz2 --strip-components=1
        CPPFLAGS="-I/opt/newpat-libdeflate/include" LDFLAGS="-L/opt/newpat-libdeflate/lib" \
            ./configure --prefix=/usr/local --with-libdeflate
        make -j"$(nproc)" samtools
        nm --defined-only samtools | grep -w libdeflate_deflate_decompress
        install -m 0755 samtools /build/samtools
    '
shared=(--env NEWPAT_SAMTOOLS_EVIDENCE=/evidence/fingerprints --env NEWPAT_SAMTOOLS_INPUTS=/fixed)
binary=(--mount "type=bind,source=$work/samtools,target=/usr/local/bin/samtools,readonly")
docker run --rm --network=none --entrypoint sha256sum "$image" /usr/local/bin/samtools \
    | cut -d' ' -f1 > "$evidence/samtools.sha256"
run_suite "$evidence" "${shared[@]}" --env NEWPAT_SAMTOOLS_MODE=capture \
    --mount "type=bind,source=$work/inputs,target=/fixed"
docker image inspect --format '{{.Id}}' "$image" > "$evidence/baseline/image-id"
docker run --rm --network=none "${binary[@]}" --entrypoint sha256sum "$image" /usr/local/bin/samtools \
    | cut -d' ' -f1 > "$evidence/baseline/samtools.sha256"
run_suite "$evidence/baseline" "${shared[@]}" "${binary[@]}" --env NEWPAT_SAMTOOLS_MODE=replay \
    --mount "type=bind,source=$work/inputs,target=/fixed,readonly"
