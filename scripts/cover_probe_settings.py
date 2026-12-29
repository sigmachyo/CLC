"""Only the private probe worker sets this isolated storage root."""
from kclc.settings.development import *

EDITORIAL_STORAGE = Path(os.environ["PROBE_ROOT"])
if not DATABASES["default"]["NAME"].startswith("test_") or EDITORIAL_STORAGE.parent != Path("/tmp"):
    raise RuntimeError("Probe requires disposable storage and a test database")
