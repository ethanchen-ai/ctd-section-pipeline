# ==============================================================================
# Dockerfile for ctd-section-pipeline
# Multi-runtime environment: Python (matplotlib/scipy/numpy/pandas) + Julia (DIVAnd)
# ==============================================================================

FROM python:3.11-slim

LABEL maintainer="Oceanographic Research Team"
LABEL description="Containerized environment for CTD data processing, DIVAnd interpolation, and ODV section plotting"

# 1. 安裝系統相依套件
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 2. 安裝 Python 套件 (資料處理、地形讀取、科學繪圖、Word/Excel 解析)
RUN pip install --no-cache-dir \
    numpy \
    pandas \
    scipy \
    matplotlib \
    tifffile \
    h5py \
    gsw \
    cmocean \
    python-docx \
    openpyxl \
    requests \
    python-dotenv

# 3. 安裝 Julia 1.10 LTS 並預先編譯 DIVAnd 套件
ENV JULIA_VERSION=1.10.2
ENV JULIA_DIR=/opt/julia
RUN mkdir -p ${JULIA_DIR} && \
    curl -fsSL https://julialang-s3.julialang.org/bin/linux/x64/1.10/julia-${JULIA_VERSION}-linux-x86_64.tar.gz | tar -xz -C ${JULIA_DIR} --strip-components 1
ENV PATH="${JULIA_DIR}/bin:${PATH}"

# 預裝 Julia DIVAnd 套件
RUN julia -e 'using Pkg; Pkg.add(["DIVAnd", "DelimitedFiles"]); using DIVAnd'

# 4. 建立工作區
WORKDIR /workspace

# 預設執行主調度腳本
ENTRYPOINT ["python", "scripts/run_pipeline.py"]
CMD ["--help"]
