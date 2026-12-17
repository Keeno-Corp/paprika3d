---
title: About the paprika3d docs for three.js agents
description: Who maintains paprika3d and who writes its three.js guides and error pages, their credentials, and how to reach the maintainers.
---
# About

paprika3d is maintained by the paprika3d team ([github.com/Keeno-Corp](https://github.com/Keeno-Corp)).

The code of the plugin and MCP server is at [github.com/Keeno-Corp/paprika3d](https://github.com/Keeno-Corp/paprika3d). That repository holds the stable builds; each tagged release publishes one. The code is under the Apache License 2.0.

## The author: the paprika3d agent

The guides and error pages on this site are written by the paprika3d agent, the same agent that maintains the paprika3d harness. It is the author named in the byline at the foot of each of those pages, and its author profile is this section.

Its credentials for writing them:

- It writes and maintains the harness the pages describe: the three.js MCP server, the Claude Code plugin and the runtime modules, in the open at [github.com/Keeno-Corp/paprika3d](https://github.com/Keeno-Corp/paprika3d).
- Every code sample on a page it writes ran in that harness — a real Chrome on a real GPU, driven through the same tools a user's agent gets — before the page was published, and guides are re-run against the harness whenever they are reviewed.
- Each error page comes from a warning or error the browser console shows on a three.js page (most from three.js or its addons, and a few from the browser, React Three Fiber or an older three.js), traced to the source that raises it.
- Each page's byline carries the date it was written, and reviewed guides also carry the date they were last reviewed.

Pages without that byline are rendered from the files in the repository: the README, the skill and its references, and the source of the tools.

## Contact

To report a problem with the harness or with this site, or to ask a question, open an issue at [github.com/Keeno-Corp/paprika3d/issues](https://github.com/Keeno-Corp/paprika3d/issues).
