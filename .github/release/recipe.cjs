'use strict';

// What is special to this repository. release.cjs does the rest. See docs/releasing.md.
const version = text => JSON.parse(text).version;

module.exports = {
  branch: 'main',
  versionFile: '.claude-plugin/plugin.json',
  readVersion: version,
  versions: (read, all) => ({
    '.codex-plugin/plugin.json': version(read('.codex-plugin/plugin.json')),
    '.antigravity-plugin/plugin.json': version(read('.antigravity-plugin/plugin.json')),
    // The main plugin has a folder of its own. The version file above belongs to the optional hook at the root.
    ...Object.fromEntries(['.claude-plugin', '.codex-plugin', '.antigravity-plugin'].map(folder => `plugins/decision-router/${folder}/plugin.json`)
      .map(name => [name, version(read(name))])),
    'decision_router/evidence.py': all('decision_router/evidence.py', /^RELEASE = "v(.+)"$/gm),
    'the first entry of CHANGELOG.md': read('CHANGELOG.md').match(/^## v(\S+)/m)?.[1],
    'README.md badge link': all('README.md', /releases\/tag\/v(\S+)"><img src="docs\/art\/release\.svg"/g),
    'README.md badge text': all('README.md', /alt="v(\S+) 릴리스"/g),
    'README.md release notes link': all('README.md', /\[v(\S+) 릴리스 노트\]/g),
    'README.md release notes path': all('README.md', /릴리스 노트\]\(docs\/releases\/v(\S+)\.md\)/g),
    ...Object.fromEntries(['README.md', 'README.en.md', 'docs/installation.md']
      .map(name => [`${name} Antigravity address`, all(name, /decision-router\/tree\/v(\d+\.\d+\.\d+)\//g)])),
    'README.en.md release notes path': all('README.en.md', /\(docs\/releases\/v(\S+)\.md\)/g),
    'docs/references.md': all('docs/references.md', /^This document records .*?\(v(\d+\.\d+\.\d+),/gm),
    'docs/art/release.svg': all('docs/art/release.svg', /v(\d+\.\d+\.\d+)/g),
  }),
  // The host installation test runs on pull requests and by hand, not on main.
  checks: [{ workflow: 'test.yml', mayBeSkipped: ['native-hosts'] }],
  wait: 40, // minutes; the checks took about 3
  titleInBody: true,
  // Releases of this repository have had no attached files since v0.7.0. The plugin is installed from the repository.
  assets: () => [],
  build() {},
  // The text of v0.23.0 was changed by hand when it was published, so an older one is compared.
  baseline: { tag: 'v0.22.0' },
};
