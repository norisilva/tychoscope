"""Small repositories written to disk for the checks to read."""


def make_tree(root, files):
    """Write ``files``, a map of POSIX paths to text or bytes, under ``root``."""
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
    return root
