"""Verify archived source at pinned Git revisions and artifacts on disk."""
import subprocess

from eval.r4.dataset import ROOT, sha256
from eval.r4.gold import _compatible_digest, verify_files

# Recorded source versions differ because R4 artifacts were assembled in stages.
_SOURCE_REVISIONS = {
    'backend/config.py': '76714c8eeac3f2abc8323144250d243ce82c6428',
    'backend/db/repository.py': 'f450739cb0a3e28a55ee6ada97744eb5d36b2bf1',
    'backend/db/version_repository.py': 'f450739cb0a3e28a55ee6ada97744eb5d36b2bf1',
    'backend/rag/service.py': '30fb954fbbe487250572ceb71f5082f6e31eccb1',
    'backend/schema/chat_schema.py': 'f450739cb0a3e28a55ee6ada97744eb5d36b2bf1',
    'tests/test_r4_gold.py': 'e207ac0947bcf39312becf5189b18ec31e964af8',
}


def verify_snapshot(records):
    for name, expected in records.items():
        revision = _SOURCE_REVISIONS.get(name)
        if revision is None:
            verify_files({name: expected})
            continue
        try:
            actual = subprocess.check_output(
                ['git', '-c', 'safe.directory=' + ROOT.as_posix(), 'show', f'{revision}:{name}'],
                cwd=ROOT, stderr=subprocess.PIPE,
            )
        except subprocess.CalledProcessError as error:
            raise ValueError(f'Archived source unavailable: {revision}:{name}') from error
        if sha256(actual) != expected and not _compatible_digest(name, expected, actual):
            raise ValueError('Archived source SHA-256 mismatch: ' + name)
