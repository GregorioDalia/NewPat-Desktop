# Scientific base and CRAN snapshot are pinned inputs. Changes require the
# scientific regression suite against the resulting image.
FROM rocker/r-ver:4.4.2@sha256:df26749182af64d5263bf64149d51a427b476ed28c4e046997143be3f97fdd7c AS base

ARG SAMTOOLS_VERSION=1.25
ARG SAMTOOLS_SHA256=8bbd2b3cb447953149a74ab0b00e3ec4e88a789a27b8373a31fa6b5b2dee02b1
ARG LIBDEFLATE_VERSION=1.27
ARG LIBDEFLATE_SHA256=fd87458fadf2cbac51d66762c81f41ed7c7a2bb42047f3c4e6cb74675bae9c72

# Use the upstream decoder with runtime CPU dispatch. Keep CMake and the
# test executables out of the scientific image and leave system codecs alone.
FROM base AS deflate-build
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates cmake curl zlib1g-dev \
    && curl -fsSL --retry 3 \
        "https://github.com/ebiggers/libdeflate/releases/download/v${LIBDEFLATE_VERSION}/libdeflate-${LIBDEFLATE_VERSION}.tar.gz" \
        -o /tmp/libdeflate.tar.gz \
    && printf '%s  %s\n' "$LIBDEFLATE_SHA256" /tmp/libdeflate.tar.gz | sha256sum --check --strict - \
    && mkdir /tmp/libdeflate \
    && tar -xzf /tmp/libdeflate.tar.gz -C /tmp/libdeflate --strip-components=1 \
    && cmake -S /tmp/libdeflate -B /tmp/build -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DLIBDEFLATE_BUILD_SHARED_LIB=OFF \
        -DLIBDEFLATE_BUILD_TESTS=ON -DLIBDEFLATE_BUILD_GZIP=OFF \
        -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_INSTALL_PREFIX=/opt/newpat-libdeflate \
    && cmake --build /tmp/build --parallel "$(nproc)" \
    && ctest --test-dir /tmp/build --no-tests=error --output-on-failure \
    && cmake --install /tmp/build \
    && test "$(awk '$2 == "LIBDEFLATE_VERSION_STRING" {print $3}' /opt/newpat-libdeflate/include/libdeflate.h)" = "\"$LIBDEFLATE_VERSION\"" \
    && install -m 0644 /tmp/libdeflate/COPYING /opt/newpat-libdeflate/COPYING \
    && printf '{"version":"%s","source_sha256":"%s","linkage":"static"}\n' \
        "$LIBDEFLATE_VERSION" "$LIBDEFLATE_SHA256" > /opt/newpat-libdeflate/source.json

FROM base
ENV NEWPAT_CRAN_REPOSITORY=https://p3m.dev/cran/__linux__/noble/2025-02-27
COPY --from=deflate-build /opt/newpat-libdeflate/ /opt/newpat-libdeflate/
COPY src/newpat_scientific/checked_bai.c /opt/newpat/lib/newpat_scientific/

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        libbz2-dev \
        libcairo2-dev \
        libcurl4-openssl-dev \
        libfontconfig1-dev \
        libfreetype6-dev \
        libfribidi-dev \
        libharfbuzz-dev \
        libicu-dev \
        libjpeg-dev \
        liblzma-dev \
        libncurses-dev \
        libpng-dev \
        libssl-dev \
        libtiff-dev \
        libxml2-dev \
        python3 \
        zlib1g-dev \
    && curl -fsSL \
        "https://github.com/samtools/samtools/releases/download/${SAMTOOLS_VERSION}/samtools-${SAMTOOLS_VERSION}.tar.bz2" \
        -o /tmp/samtools.tar.bz2 \
    && printf '%s  %s\n' "$SAMTOOLS_SHA256" /tmp/samtools.tar.bz2 | sha256sum --check --strict - \
    && mkdir -p /tmp/samtools-src \
    && tar -xjf /tmp/samtools.tar.bz2 -C /tmp/samtools-src --strip-components=1 \
    && cd /tmp/samtools-src \
    && CPPFLAGS="-I/opt/newpat-libdeflate/include" LDFLAGS="-L/opt/newpat-libdeflate/lib" \
        ./configure --prefix=/usr/local --with-libdeflate \
    && make -j"$(nproc)" \
    && make install \
    && hts="htslib-${SAMTOOLS_VERSION}" \
    && install -d /usr/local/lib/newpat \
    && cc -std=c11 -O2 -Wall -Wextra -I"$hts" /opt/newpat/lib/newpat_scientific/checked_bai.c "$hts/libhts.a" \
        -L/opt/newpat-libdeflate/lib $(sed -n 's/^HTSLIB_static_[A-Z]* = //p' "$hts/htslib_static.mk") \
        -o /usr/local/lib/newpat/checked-bai \
    && nm --defined-only /usr/local/lib/newpat/checked-bai | grep -w libdeflate_deflate_decompress \
    && sha256sum /usr/local/bin/samtools | cut -d' ' -f1 > /usr/local/lib/newpat/samtools.sha256 \
    && nm --defined-only /usr/local/bin/samtools | grep -w libdeflate_deflate_decompress \
    && install -D -m 0644 LICENSE /usr/share/doc/newpat-samtools/samtools/LICENSE \
    && install -D -m 0644 "htslib-${SAMTOOLS_VERSION}/LICENSE" \
        /usr/share/doc/newpat-samtools/htslib/LICENSE \
    && install -D -m 0644 "htslib-${SAMTOOLS_VERSION}/htscodecs/LICENSE.md" \
        /usr/share/doc/newpat-samtools/htscodecs/LICENSE.md \
    && install -D -m 0644 lz4/LICENSE /usr/share/doc/newpat-samtools/lz4/LICENSE \
    && rm -rf /tmp/samtools-src /tmp/samtools.tar.bz2 \
    && install -d /usr/share/newpat \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

RUN install2.r --error --skipinstalled --ncpus -1 --repos "$NEWPAT_CRAN_REPOSITORY" \
      argparse \
      ComplexUpset \
      jsonlite \
      openxlsx \
      optparse \
      patchwork \
      readxl \
      tidyverse

COPY docker/scientific-runtime/r-packages.tsv /usr/share/newpat/r-packages.tsv
COPY docker/scientific-runtime/verify-packages.R /usr/local/lib/newpat/verify-packages.R
RUN Rscript /usr/local/lib/newpat/verify-packages.R \
    && test "$(samtools --version-only)" = "${SAMTOOLS_VERSION}+htslib-${SAMTOOLS_VERSION}" \
    && samtools --version | grep -q 'libdeflate=yes' \
    && R --version | head -n 1

# Cairo embeds readable Latin/Greek sample labels in presentation PDF copies.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && dpkg-query -W -f='${binary:Package}\t${Version}\t${db:Status-Status}\n' > /usr/share/newpat/apt-versions.tsv \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Bundle only reviewed code and notices. Do not copy arbitrary local files or
# mount the host project over this path in production.
COPY src/newpat_scientific/dnp_index.c /opt/newpat/lib/newpat_scientific/
RUN cd /tmp \
    && cp /opt/newpat/lib/newpat_scientific/dnp_index.c . \
    && cc -std=c11 -O2 -Wall -Wextra -fPIC -shared -DNEWPAT_DNP_WRITER dnp_index.c -o /usr/local/lib/newpat/dnp_writer.so \
    && python3 -c 'import ctypes; ctypes.CDLL("/usr/local/lib/newpat/dnp_writer.so").newpat_compact_rows' \
    && R CMD SHLIB -o /usr/local/lib/newpat/dnp_index.so dnp_index.c \
    && Rscript --vanilla -e 'dll <- dyn.load("/usr/local/lib/newpat/dnp_index.so"); stopifnot(!is.null(getNativeSymbolInfo("newpat_scan_rows", dll)))' \
    && rm dnp_index.c dnp_index.o
COPY LICENSE THIRD_PARTY_NOTICES.md /opt/newpat/
COPY scientific/SHA256SUMS /opt/newpat/scientific/SHA256SUMS
COPY scientific/vendor/DNPcall/DNPcall.R scientific/vendor/DNPcall/LICENSE /opt/newpat/scientific/vendor/DNPcall/
COPY scientific/vendor/NEWPAT/LICENSE /opt/newpat/scientific/vendor/NEWPAT/LICENSE
COPY scientific/vendor/NEWPAT/SNPcall/SNPcall.R /opt/newpat/scientific/vendor/NEWPAT/SNPcall/SNPcall.R
COPY scientific/vendor/NEWPAT/contamination/detect_contamination.R /opt/newpat/scientific/vendor/NEWPAT/contamination/detect_contamination.R
COPY scientific/vendor/NEWPAT/CPI_from_cffDNA/cfDNA_CPI_estimator.R /opt/newpat/scientific/vendor/NEWPAT/CPI_from_cffDNA/cfDNA_CPI_estimator.R
COPY scientific/vendor/NEWPAT/CPI_postnatal/Postnatal_CPI.R /opt/newpat/scientific/vendor/NEWPAT/CPI_postnatal/Postnatal_CPI.R
COPY scientific/vendor/NEWPAT/Fetal_sex/Fetal_sex.R /opt/newpat/scientific/vendor/NEWPAT/Fetal_sex/Fetal_sex.R
COPY src/newpat_scientific/fetal_sex.py src/newpat_scientific/cpin.py src/newpat_scientific/cpi_frequencies.py src/newpat_scientific/cpin_precision.py src/newpat_scientific/dnp_frequency_usage.py src/newpat_scientific/settings.py src/newpat_scientific/settings.R src/newpat_scientific/read_identity.R src/newpat_scientific/settings_data.json /opt/newpat/lib/newpat_scientific/
COPY engine/main.py /opt/newpat/engine/main.py
COPY src/newpat_scientific/__init__.py src/newpat_scientific/errors.py src/newpat_scientific/chromosomes.py src/newpat_scientific/locus_review.py src/newpat_scientific/panels.py src/newpat_scientific/files.py src/newpat_scientific/contamination.py src/newpat_scientific/snp.py src/newpat_scientific/snp_summary.py src/newpat_scientific/snp_parallel.py src/newpat_scientific/caller_budget.py src/newpat_scientific/dnp.py src/newpat_scientific/cpi.py src/newpat_scientific/catalog.py src/newpat_scientific/plan.py src/newpat_scientific/executor.py src/newpat_scientific/coordination.py src/newpat_scientific/desktop_scheduling.py src/newpat_scientific/outputs.py src/newpat_scientific/presentation.py src/newpat_scientific/presentation.R src/newpat_scientific/plots.R src/newpat_scientific/performance.py /opt/newpat/lib/newpat_scientific/
COPY src/newpat_scientific/catalog_data/ /opt/newpat/lib/newpat_scientific/catalog_data/
COPY src/newpat_scientific/scratch.py src/newpat_scientific/bai.py src/newpat_scientific/overlap.py src/newpat_scientific/dnp_pileup.py src/newpat_scientific/dnp_blocks.R src/newpat_scientific/progress.py src/newpat_scientific/progress.R /opt/newpat/lib/newpat_scientific/
COPY src/newpat_scientific/parallel.py src/newpat_scientific/parallel.R /opt/newpat/lib/newpat_scientific/
COPY src/newpat_scientific/cpi_staging.py src/newpat_scientific/reference_index.py /opt/newpat/lib/newpat_scientific/
RUN python3 /opt/newpat/engine/main.py verify \
    && python3 /opt/newpat/engine/main.py catalog --json > /tmp/newpat-catalog-check.json \
    && rm /tmp/newpat-catalog-check.json

# Docker copies this directory metadata into each new anonymous volume.
# Mode 1777 permits the selected non-root Linux user to create private scratch.
RUN install -d -m 1777 /scratch

# The client explicitly selects the bundled workflow or an isolated runtime probe.
WORKDIR /workspace/newpat-desktop
