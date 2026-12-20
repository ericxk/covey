const { stylelintPresetsOfSimple } = require('@lark-apaas/fullstack-presets');

module.exports = {
  extends: [ stylelintPresetsOfSimple ],
  ignoreFiles: [
    'node_modules/**',
    'dist/**',
    'dist-v2/**',
    'build/**',
    'coverage/**',
    'source_package/**',
    '*.min.css',
  ],
};
