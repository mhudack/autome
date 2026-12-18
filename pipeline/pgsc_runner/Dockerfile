# Throwaway pgsc_calc runner. Nextflow with the conda profile (micromamba),
# no Docker: Fly machines are Firecracker VMs without a container runtime.
# Everything stateful lives on the volume at /data; the image is just tools.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      openjdk-17-jre-headless curl ca-certificates bzip2 zstd procps git \
      python3 python3-pip python3-venv tabix bcftools samtools rsync \
    && rm -rf /var/lib/apt/lists/*
RUN curl -Ls https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xvj -C /usr/local bin/micromamba
ENV MAMBA_ROOT_PREFIX=/data/mamba
RUN curl -s https://get.nextflow.io | bash && mv nextflow /usr/local/bin/nextflow && chmod +x /usr/local/bin/nextflow
ENV NXF_HOME=/data/nxf NXF_WORK=/data/work NXF_CONDA_ENABLED=true JAVA_TOOL_OPTIONS="-Xmx4g"
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir pysam
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /data
# Not `sleep infinity`: the machine stops itself after MAX_HOURS whatever it
# is doing, so a forgotten runner can't bill for days. Created Sep 27 2026 for
# a job costed at 15-20 machine-hours, it ran 13 days and cost about $200 of
# October's bill (HUD-429). run.sh is resumable; `fly machine start` gives the
# machine another MAX_HOURS.
CMD ["sh", "-c", "sleep \"${MAX_HOURS:-24}h\""]
