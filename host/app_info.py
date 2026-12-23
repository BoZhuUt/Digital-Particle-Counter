"""Single source of desktop version and persistent capture paths."""
from pathlib import Path
import sys


VERSION = '0.2.1'
DISPLAY_VERSION = f'v{VERSION} 测试版'


def collection_root():
    # A one-file executable unpacks __file__ into a temporary directory.
    if getattr(sys, 'frozen', False):
        return Path.home() / 'DigitalParticleCounter' / 'captures' / 'collections'
    return Path(__file__).resolve().parents[1] / 'captures' / 'collections'
