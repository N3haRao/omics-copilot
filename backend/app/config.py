"""Settings, read from environment variables with defaults for a local laptop."""

import os
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def find_codebank() -> Path:
    """The RNA-seq code bank, first found of:
    $CODEBANK_DIR; $COPILOT_HOME/codebank-live (the approved release on a server, docs/RELEASES.md);
    $COPILOT_HOME/codebank (the code bank's clone, before any release is approved); $COPILOT_HOME/rnaseq-codebank;
    a clone next to this site (../rnaseq-codebank, e.g. on a laptop). Nothing found: $COPILOT_HOME/codebank, which
    the site reports as missing."""
    if os.environ.get("CODEBANK_DIR"):
        return Path(os.environ["CODEBANK_DIR"]).expanduser().resolve()
    home = Path(os.environ.get("COPILOT_HOME") or Path.home() / "rnaseq-copilot").expanduser()
    for c in (home / "codebank-live", home / "codebank", home / "rnaseq-codebank", REPO_ROOT.parent / "rnaseq-codebank"):
        if (c / "manifest" / "tools.yaml").is_file():
            return c.resolve()
    return (home / "codebank").resolve()


class Settings:
    def __init__(self) -> None:
        # The RNA-seq code bank (github.com/N3haRao/rnaseq-codebank): a folder of its own, like the other code banks
        self.codebank_dir = find_codebank()
        # Uploads and analysis runs live here (not in git)
        self.data_dir = Path(os.environ.get("OMICS_DATA_DIR", REPO_ROOT / "data")).resolve()
        self.rscript = os.environ.get("RSCRIPT") or shutil.which("Rscript") or "Rscript"
        self.max_upload_mb = int(os.environ.get("MAX_UPLOAD_MB", "300"))
        # Built React app, served by the backend when present
        self.frontend_dist = Path(os.environ.get("FRONTEND_DIST", REPO_ROOT / "frontend" / "dist")).resolve()

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"


settings = Settings()
