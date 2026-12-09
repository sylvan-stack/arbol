"""Start arbol-trunk from this checkout or from a packaged Build."""

import sys
from pathlib import Path

package = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(package / "src"))
sys.path.insert(0, str(package / "runtime/site-packages"))
from arbol_installation.trunk_command import main  # noqa: E402

raise SystemExit(main(sys.argv[1:]))
