"""Build a small page-grounded local index; do not publish lecture PDFs."""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path

SELECTIONS = {
    'CT_Topic_01_Introduction_v3.pdf': [8, 10, 21],
    'CT_Topic_02_Problem_Analysis_v3.pdf': [23, 25, 26, 31, 32],
    'CT_Topic_03_Decomposition_Pattern_Recognition_v3.pdf': [33, 38, 42],
    'CT_Topic_04_Abstraction_v3.pdf': [5, 10, 22, 24, 31, 40],
    'CT_Topic_05_Algorithm.pdf': [4, 8, 18, 19, 21, 26, 29],
    'CT_Topic_06_Prototype Development, Testing, and Critical Evaluation.pdf': [13, 14, 19, 20, 21, 27, 30],
}


def build(source_dir, output):
    records = []
    for filename, pages in SELECTIONS.items():
        source = source_dir / filename
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        for page in pages:
            text = subprocess.check_output(
                ['pdftotext', '-f', str(page), '-l', str(page), '-layout', str(source), '-'],
                text=True,
            )
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            records.append({'id': f'{filename}:{page}', 'title': lines[0],
                            'source': filename, 'page': page,
                            'source_sha256': digest,
                            'excerpt': '\n'.join(lines[:-1])[:1800],
                            'kind': 'local_course_excerpt'})
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'records': len(records), 'output': str(output)}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source_dir', type=Path)
    parser.add_argument('--output', type=Path, default=Path('data/knowledge.local.json'))
    args = parser.parse_args()
    build(args.source_dir, args.output)
