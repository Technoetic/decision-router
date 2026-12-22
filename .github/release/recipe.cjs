'use strict';

// What is special to this repository. release.cjs does the rest. See docs/releasing.md.
const version = text => JSON.parse(text).version;

module.exports = {
  branch: 'main',
  versionFile: '.claude-plugin/plugin.json',
  readVersion: version,
  versions: read => ({
    '.codex-plugin/plugin.json': version(read('.codex-plugin/plugin.json')),
    '.antigravity-plugin/plugin.json': version(read('.antigravity-plugin/plugin.json')),
    'README.md release link': read('README.md').match(/\/releases\/tag\/v([^"]+)"/)?.[1],
  }),
  // The host installation test runs only by hand.
  checks: [{ workflow: 'test.yml', mayBeSkipped: ['native-hosts'] }],
  wait: 40,
  titleInBody: true,
  // Releases of this repository have had no attached files since v0.7.0. The plugin is installed from the tag.
  assets: () => [],
  build() {},
  baseline: { tag: 'v0.19.0' },
};
