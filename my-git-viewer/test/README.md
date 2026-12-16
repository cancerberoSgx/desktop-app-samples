# Tests

Real in-memory SQLite databases and real temporary git repositories, no mocks. They need
`git` but no display, and never touch `~/.my-git-viewer`. From the project root:

```bash
pip install -r requirements.txt -r test/requirements.txt
pytest test/
```
