/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */

const path = require('path')
const webpack = require('webpack')

const redocDir = path.resolve(__dirname, 'redoc')
const redocVersion = require(path.join(redocDir, 'package.json')).version

module.exports = {
  mode: 'production',
  resolve: {
    alias: {
      redoc$: path.join(redocDir, 'src/index.ts')
    },
    extensions: ['.ts', '.tsx', '.js', '.mjs', '.json'],
    fallback: {
      path: require.resolve('path-browserify'),
      buffer: require.resolve('buffer/'),
      http: false,
      fs: false,
      os: false,
      tty: false
    }
  },
  externals: {
    esprima: 'null',
    'node-fetch': 'null',
    'node-fetch-h2': 'null',
    yaml: 'null',
    url: 'null',
    'safe-json-stringify': 'null'
  },
  performance: false,
  module: {
    rules: [
      {
        test: /\.(tsx?|[cm]?js)$/,
        loader: 'esbuild-loader',
        options: {
          target: 'es2015',
          tsconfigRaw: { compilerOptions: { experimentalDecorators: true, jsx: 'react' } }
        },
        exclude: /node_modules/
      },
      {
        test: /\.css$/,
        use: ['style-loader', 'css-loader']
      }
    ]
  },
  plugins: [
    new webpack.DefinePlugin({
      __REDOC_VERSION__: JSON.stringify(redocVersion),
      __REDOC_REVISION__: JSON.stringify(`v${redocVersion}`),
      'process.env': '{}',
      'process.platform': '"browser"',
      'process.stdout': 'null'
    }),
    new webpack.ProvidePlugin({ Buffer: ['buffer', 'Buffer'] }),
    new webpack.IgnorePlugin({ resourceRegExp: /^\.\/dumper\.js$/, contextRegExp: /js-yaml/ })
  ]
}
