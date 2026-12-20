"""Commit the strategy projection only after its signal is on disk."""
import os


def persist_signal(journal_path, append, alert, position_store, new_position):
    append(journal_path, alert)
    # The vendored writer closes the file before returning.
    with journal_path.open("r+b") as journal:
        os.fsync(journal.fileno())
    position_store.save(new_position)
