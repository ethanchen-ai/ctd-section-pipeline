# ==============================================================================
# Dockerfile for ctd-section-pipeline
# Multi-runtime environment: R (terra, metR, patchwork) + Julia (DIVAnd) + Python
# ==============================================================================

FROM rocker/geospatial:4.3.3

LABEL maintainer="Oceanographic Research Team"
LABEL description="Containerized environment for CTD data processing, DIVAnd interpolation, and ODV section plotting"

# 1. 安裝系統相依與 Python
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-dev \
    wget \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 2. 安裝 Python 套件 (Word 表格解析、水瓶表填寫等)
RUN pip3 install --no-cache-dir \
    numpy \
    openpyxl \
    python-docx \
    python-dotenv \
    requests

# 3. 安裝 Julia 1.10 LTS 並預先編譯 DIVAnd 套件
ENV JULIA_VERSION=1.10.2
ENV JULIA_DIR=/opt/julia
RUN mkdir -p ${JULIA_DIR} && \
    curl -fsSL https://julialang-s3.julialang.org/bin/linux/x64/1.10/julia-${JULIA_VERSION}-linux-x86_64.tar.gz | tar -xz -C ${JULIA_DIR} --strip-components 1
ENV PATH="${JULIA_DIR}/bin:${PATH}"

# 預裝 Julia DIVAnd 套件
RUN julia -e 'using Pkg; Pkg.add(["DIVAnd", "DelimitedFiles"]); using DIVAnd'

# 4. 安裝 R 水文繪圖必要套件
RUN R -e 'install.packages(c("metR", "ggrepel", "patchwork", "jsonlite", "oce"), repos="https://cloud.r-project.org")'

# 5. 建立工作區
WORKDIR /workspace

# 預設執行主調度腳本
ENTRYPOINT ["python3", "scripts/run_pipeline.py"]
CMD ["--help"]

