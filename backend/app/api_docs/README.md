# Swagger UI and ReDoc

Files that `/docs` and `/redoc` load. The app serves them, so the pages need no other host.
They are copied unchanged from these npm packages:

| File | Package | Version | Licence |
| --- | --- | --- | --- |
| `swagger-ui-bundle.js`, `swagger-ui.css` | `swagger-ui-dist` | 5.36.0 | Apache-2.0, `swagger-ui.LICENSE.txt` |
| `redoc.standalone.js` (from `bundles/`) | `redoc` | 2.5.4 | MIT, `redoc.LICENSE.txt` |

To update one, run `npm pack --ignore-scripts <package>@<version>`, copy the files from the archive, and change this
table. The `*.js.LICENSE.txt` files name the libraries inside each bundle.
