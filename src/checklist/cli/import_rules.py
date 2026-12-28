"""Import a complete local directory without changing its contents."""
import argparse
import json
from pathlib import Path

from checklist.catalog.publish import PublicationError, Publisher, manifest_for
from checklist.catalog.versions import RuleVersions
from checklist.jobs.artifacts import FileArtifacts
from checklist.jobs.db import Database, database_path
from checklist.ports import SystemClock
from checklist.settings import Settings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--manifest", action="store_true", help="Print a manifest for the maintenance publisher")
    args = parser.parse_args(argv)
    try:
        if args.manifest:
            print(json.dumps(manifest_for(args.source), ensure_ascii=False, indent=2))
        else:
            settings = Settings.from_env()
            db = Database(database_path(settings.data_dir))
            with db.open():
                clock = SystemClock()
                artifacts = FileArtifacts(settings.data_dir / "artifacts", db, clock)
                versions = RuleVersions(settings.data_dir / "rules", db, artifacts, clock)
                print(Publisher(versions).import_directory(args.source))
    except (OSError, RuntimeError, PublicationError) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
