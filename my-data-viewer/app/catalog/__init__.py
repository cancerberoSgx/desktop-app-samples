"""Per-dialect catalog readers behind the Objects tree and the Server tab.

Each module (`postgres`, `mysql`, `sqlite`, `duckdb_files`) turns its
database's system catalogs into the dialect-neutral models in
`app/models.py` (`DbObject`, `ObjectDetails`, `DetailSection`,
`ServerView`, `QueryResult`). The driver classes in `app/drivers.py` own
the connection and delegate to these; the UI only ever sees the models,
so supporting a new dialect means adding a module here, not new UI.

Everything here is read-only.
"""
