# cmk-frontend

Holds the js sources and the theme styles.
The theme images are in `packages/cmk-ui-library/themes`.
The `dist` folder is the base for `~/share/check_mk/web/htdocs` in the site.

## Page structure

When the AI assistant is available, `div#ai-panel-container` wraps the page
content inside `#content_area`. Don't use `#content_area > …` or
`:has(> …)`; use descendant selectors.

## webpack-watch

`npm run build-watch` is a a simple watch mode for js/css files.
To play together with a site its `etc/apache/conf.d/check_mk.conf` has
to be adapted. Either use the `-w` option of `omd-vonheute` or replace the
paths to `/omd/sites/*` in the following lines :

```
Alias /heute/check_mk /omd/sites/heute/share/check_mk/web/htdocs
<Directory /omd/sites/heute/share/check_mk/web/htdocs>
```

With the path to `packages/cmk-frontend/dist/` of your git (e.g.
`/home/aa/git/check_mk/packages/cmk-frontend/dist/`). After that `npm run
webpack-watch` you can run webpack in watch mode.
