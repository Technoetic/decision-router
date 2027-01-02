# Third-party notices

This plugin uses only the Python standard library at run time and bundles no third-party package. The plugin itself is released under the MIT License ([LICENSE](LICENSE)). This file records material adapted from other projects.

## gitleaks

`skills/label-many/scripts/decision_router/inputs.py` (`_GITLEAKS_RULES`) adapts nine token rules from the default configuration of [gitleaks](https://github.com/gitleaks/gitleaks) (`config/gitleaks.toml`, header `minVersion = "v8.25.0"`, read on 2026-12-14 from the default branch at commit `5f6ec56cfa6f8c67648d863582c7ae2f206d5c1c`). The rules were changed as described in [docs/deviations.md](https://github.com/Technoetic/decision-router/blob/main/docs/deviations.md). gitleaks is distributed under the following license.

```text
MIT License

Copyright (c) 2019 Zachary Rice

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## detect-secrets

The rule `_URI_CREDENTIALS` in `skills/label-many/scripts/decision_router/inputs.py` follows the idea of the `BasicAuthDetector` plugin of [Yelp/detect-secrets](https://github.com/Yelp/detect-secrets) (Apache License 2.0). It was written anew and copies no code or text from that project.
