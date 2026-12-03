# Documentation

This directory contains the KVCacheStore SDK documentation site, built with
[Hugo Extended 0.140.0+](https://gohugo.io/) and the
[Lotus Docs](https://github.com/colinwilson/lotusdocs) theme.

The theme also requires [Dart Sass](https://sass-lang.com/dart-sass/) on `PATH`.

## Run locally

```bash
hugo server --buildDrafts --disableFastRender
```

## Build

```bash
hugo --gc --minify
```

Output is written to `public/`.

If deploying under a subpath, set `baseURL` accordingly.
