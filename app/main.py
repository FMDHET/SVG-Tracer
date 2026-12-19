"""Einstiegspunkt. Bewusst ohne Qt-Import auf Modulebene: der Trace-Prozess lädt dieses
Modul ebenfalls und soll dabei nicht die ganze Oberfläche mitladen."""
import multiprocessing
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from gui import main

    main()
