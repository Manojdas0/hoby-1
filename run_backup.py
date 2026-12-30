"""Manual backup/restore utility. Run only in a trusted environment with MongoDB Database Tools installed."""
import argparse
from services.backup_service import create_mongodump, restore_mongodump

parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command", required=True)
sub.add_parser("create", help="Create a compressed mongodump archive")
restore = sub.add_parser("restore", help="Restore an archive; destructive to matching collections")
restore.add_argument("archive")
restore.add_argument("--confirm", required=True)
args = parser.parse_args()
if args.command == "create":
    print(create_mongodump())
else:
    restore_mongodump(args.archive, args.confirm)
    print("Restore completed")
