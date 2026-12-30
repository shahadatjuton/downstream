# Changelog

All notable changes to IDM Clone. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.6.0] - 2026-12-29

### Added
- **Installs and runs with Windows Smart App Control turned on.** Double-click
  `Install IDM Clone.cmd`: the app runs on the signed python.org interpreter in a private
  environment under `%LOCALAPPDATA%\Programs\IDM Clone`, with shortcuts, the browser connector,
  magnet/.torrent links and an Apps & Features entry with an uninstaller. Smart App Control blocks
  the unsigned setup exe and portable exe.
- **Hold Alt while clicking a link** to let the browser download it instead of IDM Clone, as in IDM.
- **Download progress window** (one per download, like IDM's): address, status, file size,
  downloaded, transfer rate, time left and resume capability, an overall bar, and under
  "Show details" the start position and progress of every connection plus a speed graph.
  Tabs for a per-download **speed limiter** and **options on completion**. It opens when a
  download starts (Settings › General to turn that off) and on double-click / Enter / Ctrl+P.
- **File properties** (Alt+Enter): type, status, size, save path, address, referer, checksum,
  last error, and an editable description.
- **Refresh download address**: give an unfinished download a fresh link when the old one
  expired; what is already on disk is kept.
- **Redownload** a file from the first byte.
- **Queue controls**: "Download later" in the add dialog, **Start Queue** / **Stop Queue**
  (running downloads finish, nothing new starts) and **Stop All** on the toolbar.
- **Speed limiter switch** (Downloads › Speed limiter): turns the limit on and off without
  opening Settings, applies to running downloads immediately, and is shown in the status bar.
- **Add batch download**: a link with `*` replaced by a run of numbers (zero-padded) or letters.
- **Export / import** the links of the list as a text file.
- **Open with…** in the File menu, the context menu and the "Download complete" dialog.
- A **Description** you can type when adding a download; it shows in the Description column.
- **Queues**: besides the main download queue you can create named queues, each with its own
  time window, weekdays and number of files downloaded at once (toolbar › Scheduler). They are
  listed under **Queues** in the category tree; right-click downloads › Move to queue. With a
  queue chosen in the tree, Start Queue / Stop Queue act on that queue only.
- **Site grabber** (Tasks › Run site grabber, Ctrl+G, toolbar): lists every file, image and
  media source a web page links to, optionally reading the pages it links to on the same site,
  with type and text filters; the ticked links go to the add dialog.
- **Move / rename** (F2): move a finished file, or the partial data of a stopped download, to
  another folder or name; the list entry follows it.
- **Drop target** (View › Drop target): a small always-on-top tile to drag links onto, even
  while the main window is in the tray. Its position is remembered.
- **Toolbar options** (View › Toolbar): small buttons, labels on or off, and which buttons show.
- **Synchronisation queues**: give a queue a "check for changed files every N hours" interval
  (Scheduler); its finished files are compared with the server and a changed one is downloaded
  again in place of the old copy. Downloads › Synchronise queue now does it at once.
- **Single files out of a zip**: tick files in "Preview contents…" and only those are fetched;
  the rest of the archive is never transferred.
- **The download starts while the file-info dialog is still open**, so part of the file is
  there by the time you press Start. Cancel throws it away. (Settings › General.)
- **SOCKS proxies** (`socks5://`, `socks5h://`, `socks4://`) and a separate proxy for https
  links (Settings › Connection).
- **Sounds per event** (Settings › Sounds): finished, failed, all finished; a Windows sound or
  a `.wav` file of your own.
- **Category picker** in the add dialog, with "New…" to create a category on the spot.
- **Grabber projects**: save a page with its options and filter and run it again later.
- **Dial-up / VPN** (Settings › Connection): open a Windows connection when a download starts
  and close it when everything has finished.
- **FTP downloads** (`ftp://`), with resume and several connections like HTTP downloads. Logins
  come from the address, from the add dialog, or from the saved logins.
- **Download limits** (Settings › Connection): at most N MB every H hours, for connections with
  a traffic allowance. When it is used up, downloads wait and continue by themselves.
- **ZIP preview**: "Preview contents…" in the add dialog lists the files inside a zip on the
  server without downloading it.
- **Download all links / selected links with IDM Clone** in the browser's right-click menu; the
  page's links open in the grabber list to pick from.
- **Capture rules** in the browser extension: only catch chosen file types, never catch from
  chosen sites.
- **IDM export files** (`.ef2`) can be imported and written, to move a list to or from
  Internet Download Manager.
- **Drag finished files out** of the list into Explorer or another program.
- **Add a site login by hand** (Settings › Connection › Saved logins › Add…).
- **IDM's command line** is accepted: `/d URL /p folder /f name`.
- The tray icon shows a green dot while something is downloading.
- **Undo for "remove from list"**: an Undo link in the status bar (or Ctrl+Z) puts the entries
  back where they were for 12 seconds.
- **Progress on the taskbar button**, as browsers show for their downloads.
- Optional **sound when a download finishes** (Settings › General).
- **Unpack archives**: right-click a finished zip, tar, 7z or rar › Extract here, or let it
  happen automatically (Settings › General). The files go into a folder beside the archive;
  7z and rar need 7-Zip or WinRAR. Members that try to write outside that folder are refused.
- **Per-site rules** (Settings › Sites): connections, speed limit and User-Agent for single
  sites; a rule for `example.com` also covers its sub-domains.
- **Remote control** (Settings › Remote control): a local HTTP API to list, add, pause, resume
  and remove downloads from scripts. Off by default, 127.0.0.1 only, token required.
- **Video metadata**: title, uploader and date are written into downloaded videos, and the
  thumbnail can be embedded as cover art (Settings › Video; both need ffmpeg).
- **Playlists**: a link to a YouTube playlist or channel (or a playlist on other sites yt-dlp
  knows) offers "Whole playlist: N videos…" in the add dialog. Tick the videos, pick one
  quality for all, optionally number the files in playlist order and put them in a folder
  named after the playlist.
- **Subtitles** for videos: choose the languages (`en`, `en,de`, `all`); they are saved beside
  the video as `.srt` (the site's own format without ffmpeg).
- **Automatic retry**: a download that fails on a network or server error starts again by
  itself (3 times, 30 s apart by default; Settings › Connection). Missing files, refused
  logins, checksum mismatches and full disks are not retried. The Status column shows
  "retry 1 of 3 in 30 s".
- **Free-space check** before a download starts, instead of failing half way through.
- **Run a program after each download** (Settings › General), for example a virus scanner;
  `{file}` stands for the finished file.
- **Remembered folders**: "Remember this folder for Video files" in the add dialog, a Recent
  button with the folders used lately, and `Video: mp4 mkv => D:\Movies` in Settings ›
  Categories.
- **Catch a new link from the browser**: "Refresh download address" can open the download page
  and take the next file the browser starts as the new address of the stopped download, which
  then continues where it was.
- **Silent browser downloads** (Settings › General): files caught in the browser start at once
  without the dialog.
- "Open the file when this download finishes" in the progress window.
- **Browser extension: "Download this video" panel**, like IDM's. It appears by itself when a
  video starts playing (before, a button showed only while the mouse moved over the video and
  vanished after a second), sits above the player when the page has free room there and inside
  the corner otherwise, follows the player while scrolling, resizing and in full screen, and
  has a menu listing the page's video and the media files seen on the tab. ✕ hides it for that
  video. Silent looping background videos get it only under the mouse.

### Changed
- **Errors in plain words.** "The file is not on the server (404). It may have been moved or
  deleted." instead of `ClientResponseError: 404, message='Not Found'`, with what to do next,
  in the add dialog, details, properties, tooltips and tray messages. The raw message stays in
  the tooltip.
- **Readable dates** in the list: "Today 13:46", "Yesterday", "Sun", "21 Dec" (the exact time
  is in the tooltip). Failed downloads colour only their name and status red, and selected rows
  keep their status colours.
- **A much lighter, steadier list.** Only rows that changed are repainted, and rows are inserted
  and removed one at a time: with 500 downloads a refresh takes about 1 ms instead of 60 ms.
  The selection and the scroll position no longer reset when a download is added, removed or
  moved in the queue.
- **Progress bars move smoothly** (repainted about 12 times a second) while speed and time left
  are averaged, so the numbers stay readable instead of flickering.
- The list and the category tree scroll by pixels instead of jumping a row at a time.
- **Move / rename runs in the background**; the window stays usable while a large file is moved.
- After removing downloads, the next row is selected so the keyboard keeps working.
- In the dark theme the title bars of all windows are dark too.
- **The main window is laid out like IDM**: Tasks / File / Downloads / View / Help menus, a
  colour toolbar (Add URL, Resume, Stop, Stop All, Delete, Delete Completed, Options,
  Scheduler, Start Queue, Stop Queue), and a **category tree** in which Unfinished and Finished
  each have the categories under them.
- **Download list**: compact rows (about twice as many fit), the icon Windows uses for each
  file type, and IDM's column order: File name, Size, Status, Progress, Time left, Transfer
  rate, Date added, Description.
- The details pane is hidden by default (View › Details pane, Ctrl+D); the progress window and
  File properties cover what it showed.
- "Download complete" shows the address and the full saved path.
- The column layout saved by 0.5.0 is not carried over, because the column order changed.

### Fixed
- Ctrl+N, Delete and Ctrl+, did nothing: each shortcut was registered by both the menu and the
  toolbar, and Qt ignores a shortcut that two actions claim. Every command is now one action.
- Saving Settings could rebuild the category list from the old settings.
- **Video downloads failed with "ffmpeg is not installed"** when Windows (Smart App Control)
  refused to start the ffmpeg the app had downloaded. The app now checks that ffmpeg really
  starts, says when Windows blocks it, offers single-file qualities, and retries a download that
  needed merging as a single file. "Install ffmpeg" now fetches the gyan.dev release build,
  which Smart App Control allows, instead of a daily build it blocks.
- **Facebook videos without ffmpeg were offered as audio only**: Facebook's ready-made HD and SD
  files (codecs not listed) were thrown away. They are now offered first.
- YouTube without ffmpeg failed with "HTTP Error 403"; YouTube no longer serves combined files to
  any client, so the dialog and the error now say that YouTube needs ffmpeg.
- Downloads that a video site refused for a moment ("No video found", "The page needs to be
  reloaded") are retried by themselves like network errors.
- The command-line download crashed on titles the console cannot show (Bengali, emoji).
- A silent uninstall (the in-app updater, scripts) no longer stops at the "delete your settings?"
  question; it keeps your data. The uninstaller also closes a copy still running in the tray.

## [0.5.0] - 2026-11-01

### Changed
- **Download list**: the file name column is no longer squeezed to a few characters; it takes
  the space that is left after narrower default widths for the other columns, and every cell
  stays on one line (long names elide instead of wrapping). The Progress cell now complements
  the Status column instead of repeating it: "55.6% · 3.1 GB of 5.5 GB" while downloading,
  "Paused · 42.5%", "Error · HTTP 403".
- **Columns are yours**: right-click the header to show or hide columns, drag them into another
  order, or reset the layout.
- **Layout is remembered**: window size and position, sidebar width, column widths, order and
  sort, and whether the details pane is open survive a restart (stored in `ui.ini` in the data
  folder, so portable installs carry it along).
- **Details pane**: long URLs and paths elide in the middle instead of forcing the window wider
  than the link; the full text is in the tooltip and "Copy link".
- **Settings**: numeric fields and the appearance picker are compact instead of stretching across
  the dialog; the clipboard sub-option is indented and greys out when the clipboard watcher is
  off; time fields and the saved-logins list match the other inputs.
- Header hover highlight, focus ring on combo boxes, and muted disabled inputs in both themes.
- The window has a sensible minimum size (860 × 540) and opens at 1280 × 780 on first run.

### Fixed
- Links in the app, installer and README pointed at a GitHub repository that does not exist;
  "Check for updates" and the in-app installer download now use the real one.
- `register-browser.ps1` and `build-exe.ps1` had their usage comments corrupted by a stray
  control character, and `build-installer.ps1` did not parse at all (escaped quotes in the
  version lookup), so no installer could be built from it. The Inno Setup script itself failed
  to compile under Inno Setup 6 (`LoadStringFromFile` needs an `AnsiString`).

## [0.4.0] - 2026-11-01

### Added
- **BitTorrent**: magnet links, `.torrent` files and links, DHT, peer exchange, UPnP, piece map,
  fast-resume, optional seeding, upload and connection limits, and an opt-in `magnet:` /
  `.torrent` handler so browser clicks open in the app.
- **MEGA**: file and folder links, fetched with the multi-connection engine and decrypted while
  downloading; expired temporary URLs are refreshed on resume.
- **Scheduler**: run queued downloads only inside a daily time window on chosen weekdays. Downloads
  still running when the window closes are paused and continue when it opens again.
- **HTTP authentication**: sites answering 401 get a login row in the Add dialog. Saved logins are
  encrypted with Windows DPAPI for the current account and reused automatically.
- **Per-download limits**: right-click a running download to change its connection count or give
  it its own speed limit without stopping it.
- **Status and Description columns**: the failure reason ("Error · HTTP 403 Forbidden", "Timed
  out", "Disk full") and the page title or site, both sortable.
- **Duplicate warning**: the Add dialog flags links already in the list or already downloaded and
  offers "Download anyway"; it also warns when a same-named file exists.
- **yt-dlp self-update**: the newest yt-dlp release is fetched into the app data folder at startup
  and used instead of the bundled copy, so site breakages are fixed without a new app build.
  Settings › Video shows the version in use and has "Update yt-dlp now".
- **Firefox**: the extension loads in Firefox as an event page, and the installer and
  `register-browser.ps1` register the native host for it.
- **Engine logging**: start/stop, every added task, completions, failures with the reason,
  segment retries, scheduler transitions and yt-dlp updates go to `%APPDATA%\idm-clone\logs`.
- Floating **Download** button over page videos in the browser.
- **In-app update**: the installed build can download a new release and run the installer itself.
- **Portable mode**: a `portable.txt` beside the exe keeps all data in a `data` folder next to it;
  `IDM_CLONE_DATA_DIR` overrides the data folder.
- **History limit**: the list keeps the most recent finished downloads (default 500, configurable).
- Accessible names on icon-only buttons and crisp rendering at fractional display scaling.
- **Checksum verification**: paste an MD5, SHA-1, SHA-256 or SHA-512 digest in the Add dialog and
  the file is hashed before it is renamed (a mismatch keeps the .part and marks the download
  failed); right-click a finished download for "Verify checksum…".

### Changed
- Cookies and Authorization headers are protected (DPAPI) before they are written to the download
  history.
- The speed limiter no longer bursts after idle time; it caps unused credit at a quarter second.
- `ftp://` links are no longer accepted by the link validator; the engine never supported them.
- Browser cookies are no longer forwarded when a link redirects to a different host.
- The login row warns when the link is plain `http://`, since the password would travel unencrypted.

### Fixed
- A download whose connection count was lowered mid-run could keep more workers than requested.

### Internal
- Test suite runs in parallel with pytest-xdist; release notes are taken from this file.
- mypy runs in CI; download history persistence moved to `engine/history.py`.

## [0.2.0] - 2026-10-27

### Added
- Initial public release: segmented multi-connection downloads, pause and resume across restarts,
  Chrome/Edge/Brave extension, yt-dlp video downloads with quality picker, categories, clipboard
  watcher, light and dark themes, tray icon, installer and portable build.

[Unreleased]: https://github.com/shahadatjuton/downstream/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/shahadatjuton/downstream/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/shahadatjuton/downstream/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/shahadatjuton/downstream/compare/v0.2.0...v0.4.0
[0.2.0]: https://github.com/shahadatjuton/downstream/releases/tag/v0.2.0
