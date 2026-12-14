# ctd-section-pipeline

End-to-end oceanographic CTD data conversion, 1 m depth binning, Julia `DIVAnd` 2D variational interpolation, and ODV-style vertical section plotting.

## Repository layout

- [`.agents/skills/ctd-section-pipeline/SKILL.md`](.agents/skills/ctd-section-pipeline/SKILL.md): Agent skill entry point and workflow guardrails.
- [`.agents/skills/ctd-section-pipeline/README.md`](.agents/skills/ctd-section-pipeline/README.md): Detailed setup, single-folder quick start, and Docker usage.
- [`.agents/skills/ctd-section-pipeline/scripts/run_pipeline.py`](.agents/skills/ctd-section-pipeline/scripts/run_pipeline.py): Master CLI orchestrating bathymetry, CTD conversion, `DIVAnd`, and plotting.
- [`.agents/skills/ctd-section-pipeline/templates/job_config_template.json`](.agents/skills/ctd-section-pipeline/templates/job_config_template.json): Job configuration template.
- [`.agents/skills/ctd-section-pipeline/LICENSE`](.agents/skills/ctd-section-pipeline/LICENSE): MIT License.

## Quick start

1. Copy [`.env.example`](.agents/skills/ctd-section-pipeline/.env.example) to `.env` if `Rscript`, `julia`, or Sea-Bird SBE Data Processing are outside `PATH`.
2. Create a `job_config.json` from [`job_config_template.json`](.agents/skills/ctd-section-pipeline/templates/job_config_template.json).
3. Run the pipeline:

```bash
python .agents/skills/ctd-section-pipeline/scripts/run_pipeline.py --config ./job_config.json
```

To run inside Docker without installing R, Julia, or GDAL on the host, see [`compose.yml`](.agents/skills/ctd-section-pipeline/compose.yml).
