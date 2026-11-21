import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pastor.cli import main

sys.exit(main())
