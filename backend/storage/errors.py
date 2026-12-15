"""Storage errors shared by all configured backends."""


class StorageError(Exception):
    """Raised when a storage backend cannot complete an operation."""
