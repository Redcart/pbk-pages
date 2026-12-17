# pbk-pages

Public portfolio site of the PBK platform (MkDocs Material, GitHub Pages).

```bash
make install
make hooks       # one-time: run the pre-commit hooks on every git commit
make serve       # http://127.0.0.1:8000
make build       # mkdocs build --strict (what CI runs)
make dbt-docs    # generate + scrub the dbt docs from ../pbk-dbt (dev), review the diff before committing
```
