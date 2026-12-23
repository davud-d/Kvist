# Change Log

## [Unreleased]

### Changed
- Marketplace listing: new README, icon, categories and keywords
- The `inlineCompletionsAdditions` API proposal is no longer in the manifest (the Marketplace does not accept it); a separate `-proposals` package keeps it

### Added
- `Kvist` submenu in the editor context menu: Rewrite as Senior, Translate Selection, Explain and Fix, each with a diff preview before applying

### Fixed
- A request to overwrite a file shows the whole change: a long diff opens in full with one press
- Windows: the core and its helper runs no longer open a console window
- A core that stops unexpectedly shows its last error output in the chat, and the next message starts it again in the same conversation (no window reload)

## [0.1.0] - 2026-09-21

### Added
- Initial release
- Launch Kvist in VS Code integrated terminal
- Generate AI-powered commit messages from staged Git changes
- Support for Windows and Linux platforms
- Binary resolver with validation
- Integration with VS Code Git extension
