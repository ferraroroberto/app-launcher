# `data-structure` — how the app's data is built, in Settings

Every app that keeps data in SQLite shows its structure the same way: a **Settings group "Data structure"** with one row per database, each opening a sheet with its tables, its columns and the links between tables. It is read live from the file, so it never goes stale, and it holds **structure only, never a row of data**.

## Files

| File | Role |
| --- | --- |
| `data-structure.js` | `initDataStructure(group, options?)` builds the rows and the sheet and returns `{refresh}`; `describeDatabase(entry)` is what one answer reads as. Imports `icons/icons.js` and its siblings. |
| `schema-sheet.js` | The sheet: the list, the diagram, one table with its neighbours, **Copy Mermaid** and **Try again**. |
| `schema-model.js` | `schemaModel(database)` (tables by name, the links round each) and `mermaidText(model, focus?)`. No DOM. |
| `schema-diagram.js` | `layoutAll` and `layoutFocus` (pure) and `drawDiagram`: the entity-relationship diagram, drawn offline with no library. |
| `data-structure.css` | The sheet, the lists and the diagram. |
| `data-structure.html` | The group's markup and the binding. |
| `src/schema_routes.py` | The server half: `schema_router(databases, guard=...)` serves `GET /api/schema` (manifest key `schema_routes`). |

## How to vendor

1. Copy `src/schema_routes.py` into your `src/` and this `data-structure/` folder **verbatim** into your static dir (`app/webapp/static/_vendored/data/data-structure/`). It needs the vendored `settings-group`, `card`, `modal`, `button`, `icon-button`, `segmented` and `icons` folders beside it.
2. Declare each database with the label its row shows, and mount the router behind the dependency your private routes use. Resolve the path exactly as the code that writes the file does:
   ```python
   from src.runtime_data import runtime_db_path
   from src.schema_routes import SchemaDatabase, schema_router

   app.include_router(schema_router(
       [
           SchemaDatabase("main", "Main data", runtime_db_path("my-app", "main.sqlite3")),
           SchemaDatabase("usage", "Usage log", runtime_db_path("my-app", "usage.sqlite3")),
       ],
       guard=require_auth,
   ))
   ```
   Never pass `create=True` here: a file that is not there reads `Unknown`. An app that keeps labels in its config builds the same list from it, and one with its own thread pools or auth middleware calls `database_payload(database)` from its own route.
3. Link the CSS after `modal.css`:
   ```html
   <link rel="stylesheet" href="/static/_vendored/data/data-structure/data-structure.css">
   ```
4. Paste the group from `data-structure.html` into your Settings page and call `refresh()` when Settings opens. An app whose private routes need a bearer token passes its own `fetchJson`, which rejects on a non-2xx answer; one with a clipboard fallback passes its own `copyText`.
5. List `settings.data-structure` and `settings.data-structure-sheet` in your UX surface map.

## Contract

| What the file gives | Row reads | In the sheet |
| --- | --- | --- |
| tables | `7 tables` | **Tables** or **Diagram**; a table opens its neighbours, columns, links and indexes |
| no table | `0 tables` | that it has no tables yet |
| no link | the count | that the file declares none and no column name suggests one |
| missing, not a database, busy, needs recovery, unreadable | `Unknown` | the reason, and **Try again** |

- **Unknown is never empty.** An unreachable app, a late or malformed answer and a reason this component does not know all read `Unknown`. While an answer is awaited the row reads `Checking…` and opens nothing.
- **Declared and inferred links never look alike.** A foreign key in the file is a solid line. A column named `<table>_id` or `<singular>_id` is an inferred link, dashed and named "Inferred from the column name", drawn only where exactly one other table answers to the name (the exact name wins over a plural), its key is a single column and the two declared types agree. Mermaid carries the same split: `--` declared, `..` and the word `inferred`.
- **Crow's foot:** a bar is one, three toes are many, a ring is "may be none". A child's end is one when its columns are a whole key or unique index; a parent's end has a ring when a linking column may be empty.
- **No value leaves the process.** The route reads `sqlite_master` names and the structure pragmas: no row, default, CHECK, view or index SQL, path or error text.
- **Nothing is written.** The file is opened read-only, and a WAL database no process has open is read without creating its `-wal` and `-shm`. One left half-recovered by a crash reads `Unknown`, because opening it would write.
- **A transient `needs-recovery` is re-read.** While its writer opens or closes it, a healthy WAL database has for an instant a `-wal` without its `-shm`. `src/schema_routes.py` looks up to 5 times, 20 ms apart, only while the answer is `needs-recovery`; a file that keeps giving it is still `needs-recovery`. An adopter adds no retry of its own, and one carrying an app-side re-read drops it at its next re-vendor.
- A view is listed with its columns and has no links. A virtual table's internal storage tables are left out on SQLite 3.37 or newer, which can name them.
- **No poll.** Call `refresh()` when Settings opens.
- Usage ids are constants under `settings.data-structure`; the sheet's view is `settings.data-structure`. A table's name is never an id.

## Required design tokens

`--card`, `--card-2`, `--ink`, `--muted`, `--line-muted`, `--accent`, `--control-border`, `--radius-md`, `--space-xs`, `--space-sm`, `--space-md`, `--space-lg`, `--row-md`, `--icon-title`, `--font-body`, `--font-body-sm`, `--font-caption`, plus those of `settings-group`, `modal`, `segmented` and `button`.

## Don't diverge

The JS, CSS and Python are vendored verbatim; the per-app parts are the declared databases, the glyph, the fetch and the clipboard. Change anything else **here in `project-scaffolding`** and re-vendor downstream. Streamlit POC spikes are exempt.
