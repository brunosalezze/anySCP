# Changelog

All notable changes to anySCP. Versions follow [Semantic Versioning](https://semver.org/).

## 1.2.1 — 2026-12-14

### Fixed

- **Open With Default App on a server file works in the Microsoft Store version.** The
  copy was downloaded under `%LOCALAPPDATA%\anySCP`, where the Store package keeps new
  folders to itself: the other program got "Windows cannot find" the file. The copies now
  go to the system's temporary folder (`anySCP-edit`), on every platform.

### Changed

- **The toolbar over the tabs has every command of the right-click menu**, as icons:
  open, edit, open with the default app, rename, duplicate, delete, new folder, new file,
  new symbolic link, copy path, show in the file manager, add bookmark and properties.
  Hover over one for its name and key. They act on the active pane and are enabled or
  greyed out with its selection, as in the menu. Upload/Download and Move are not on it:
  each pane has its own copy button, and **F5** and **F6** still copy and move.
- **Icons in the right-click menu**, the same as the toolbar's, with new ones for the
  commands that had none.

## 1.2.0 — 2026-12-11

### Added

- **Double-click a file to edit it**, on your computer as on the server: it opens in the
  built-in editor. Files that are not text, such as images, still open with their default
  app, and *Preferences → Double-click on a local file* can open every local file that way.
  **Open With Default App** is now in the menu of local files too.
- **A more capable editor.** A find and replace box over the text, as in VS Code
  (**Ctrl+F**, **Ctrl+H**): **Enter** and **Shift+Enter** go through the matches, the
  current one framed in orange; match case, whole words and regular expressions
  (**Alt+C**, **Alt+W**, **Alt+R**); the number of matches; **Ctrl+Alt+Enter** replaces
  them all. Go to line (**Ctrl+G**); toggle comment (**Ctrl+/**); duplicate (**Ctrl+D**),
  delete (**Ctrl+Shift+K**) and move lines (**Alt+↑/↓**); zoom (**Ctrl++**, **Ctrl+-**,
  **Ctrl+0**). The status bar shows the cursor position and lets you change the
  indentation, the line endings (kept as they were in the file) and the highlighting
  language. **Ctrl+?** lists the editor's shortcuts.
- **Structured files shown the way they read best.** Markdown files open with a preview
  next to the source, scrolled together: tick a task in the preview and it is ticked in
  the text. CSV and TSV files open as a table: double-click a cell, or press **Enter** on
  a row, to edit it. **Ctrl+Z** and **Ctrl+Y** undo and redo these changes from the table
  and the preview too. JSON, JSON Lines, XML, YAML, TOML and INI files show a tree of
  their keys and values; select one to go to its line. The status bar says whether the
  file is valid, and where the first error is. **Format Document** (**Ctrl+Shift+I**)
  indents JSON and XML. **Ctrl+1**, **Ctrl+2** and **Ctrl+3** switch between the text,
  both side by side, and the preview, table or tree alone; the choice is remembered for
  each kind of file.
- **Deleting runs in the background.** Deleting files or folders no longer blocks the
  window: the delete shows in the transfer queue with a red bar that fills as the files
  go, and can be cancelled. The files being deleted are dimmed in their list until they
  are gone. A file that cannot be deleted no longer stops the others; the ones that could
  not be deleted are listed at the end.
- Quitting or closing a session tab warns about files with unsaved changes in the editor.

### Changed

- **The function key bar is over the tabs**, with an icon for each command; hover over a
  button for its key. **Copy** and **Move** point the way the files will go. In a narrow
  window the bar keeps the icons with the keys.

### Fixed

- **Open With Default App on Windows** failed with "Windows cannot find …" for files whose
  names have characters that the Windows command line treats specially, such as `&`, `^`
  or `%` (for example `R&D.pdf`), both for files on your computer and for server files
  opened from their temporary copy.

## 1.1.1 — 2026-11-24

### Changed

- **The Sites dialog is now a window of its own** that can be resized and maximized. It
  opens at the size it had last time. Escape still closes it.

## 1.1.0 — 2026-11-18

### Added

- **Jump hosts with settings of their own.** In the site dialog, the jump hosts are now
  a list: each one has its own host name, port, user name, password, authentication,
  private key and key passphrase, and proxy, just like the site itself. Add them with
  **Add**, remove them with the trash button, and move them with the up arrow. The arrow
  next to **Add** adds a copy of a saved site instead.
- **Remembered passwords and key passphrases for each machine in the chain.** The site
  and each of its jump hosts have a *Key passphrase* field and a *Remember password and
  passphrase* switch. What is remembered is used at login without asking. A passphrase
  typed when asked is remembered too, if that machine's switch is on.
- **The connection, machine by machine.** While connecting, the session shows each
  jump host and then the server, from top to bottom: whether it is waiting, connecting,
  connected or has failed, and what happened (host key, login, tunnel to the next
  machine). If the connection fails, the error page shows where it stopped.
- **Proxies anywhere in the chain.** A jump host's proxy is used to reach that jump host.
  The site's proxy is used to reach the server, through the last jump host if there are
  any.
- **Double-click a saved site** in the Sites dialog to log in to it.
- **Click the empty space of a file list** to clear its selection. The other side keeps its
  own selection.

### Changed

- Sites saved by 1.0 with jump hosts (a list of names, separated by commas) keep
  working as before. Once opened in the site dialog, they are shown and saved in the new
  form, with the site's proxy moved to the first jump host, where it was used.
- Importing from WinSCP turns a session's SSH tunnel into a jump host, with its
  password and WinSCP's proxy.

### Fixed

- A login prompt that was answered twice as it closed could use the second answer.

## 1.0.0 — 2026-11-16

First release: two-pane file transfer client for SFTP, SCP, FTP/FTPS and WebDAV, with a
transfer queue, folder synchronization, a built-in editor, saved sites, SSH jump hosts,
SOCKS and HTTP proxies, and WinSCP import. Linux (x86-64, arm64) and Windows (x64,
arm64); macOS on Apple Silicon is experimental.
