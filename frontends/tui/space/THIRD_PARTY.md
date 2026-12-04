# Third-party material

## OpenCode (MIT)

How Kvist Space shows helper agents is adapted to Rust from OpenCode's subagent interface
(https://github.com/anomalyco/opencode, `packages/tui`, version 2.4.4; the second line under a
Task is from 1.19.6):

- `src/helpers.rs`: the picker in the input's place, its filter and keys, and a helper's own
  session on screen (`routes/session/composer/subagents-tab.tsx`, `composer/index.tsx`,
  `routes/session/index.tsx`);
- `src/chat.rs`: the Task row and the completion notice (`routes/session/index.tsx`);
- `src/view.rs`: the count of working helpers in the footer (`feature-plugins/prompt/footer.tsx`);
- `src/scanner.rs`: the running squares under the input.

```text
MIT License

Copyright (c) 2025 opencode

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
