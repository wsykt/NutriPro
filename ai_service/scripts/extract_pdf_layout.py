"""Create one review-only layout artifact. Does not import into any database."""
import argparse
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from kb_forge.pdf_layout import write_layout


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--tables',action='store_true',help='Include unreviewed table candidates')
    args=parser.parse_args()
    result=write_layout(args.pdf,args.out,with_tables=args.tables)
    print(f"pages={result['page_count']} extraction={result['extraction_sha256']} review=pending")

if __name__=='__main__':main()
