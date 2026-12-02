# LaTeX Studio

LaTeX Studio exposes compilation, PDF inspection, SyncTeX navigation, annotations, and revision comparison through an MCP stdio server. The bundled sidecar HTML is a Step 2 placeholder.

## Run locally

Use Python 3.13 with PyMuPDF, pypdfium2, and Pillow. Put MiKTeX or TeX Live on PATH for compilation. BibTeX is used for classic LaTeX bibliographies. The SyncTeX CLI and latexdiff are optional.

    python -u server/mcp_server.py
    python -m unittest discover -s tests -v

The server accepts one UTF-8 JSON-RPC message per line on stdin and writes responses to stdout. Set LATEX_STUDIO_APP_HTML to override the packaged app resource. Set LATEX_STUDIO_DATA_DIR to choose where builds, snapshots, annotation files, and inspection PNGs are stored. The default is the latex-studio directory under LOCALAPPDATA or the system temporary directory.

## Install the plugin files

Run the PowerShell installer with the destination used by your plugin host.

    .\install_plugin.ps1 -Destination 'C:\path\to\plugins\latex-studio'

The host supplies PLUGIN_ROOT and PLUGIN_DATA when launching the server from mcp_config.json. The installer copies the plugin payload and leaves host registration to the host.

## Build and review

Open a document with the sidecar tool. Launching it with empty arguments shows the existing document or discovered root files. Progressive compilation publishes the first PDF while any additional bibliography and cross-reference passes run. The optional mylatexformat optimization applies to documents with an end-of-dump marker after the document begins.

Page and line numbers start at one. All crop and highlight coordinates use top-left PDF points. Revision comparisons compile in their own build area. Choose normal or diff mode in the app tool to switch between their retained snapshots.
