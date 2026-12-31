# Scripts

All are in `scripts\`. "Needs Forge" means Forge must already be running.

| Script | Does | Needs Forge |
|---|---|---|
| `setup.ps1 [-Dev]` | First-time setup, safe to repeat. `-Dev` adds test tools | no |
| `start.ps1 [-NoBrowser]` | Start Forge | no |
| `dev.ps1` | Start with restart on code changes | no |
| `update.ps1` | Newest Forge and JointLab, database updated | no (close it) |
| `test.ps1` | Run the tests | no |
| `backup.ps1` | Back up the database to `data\exports` | no |
| `scan.ps1 [-Full]` | Scan your folders | yes |
| `sync-shopify.ps1 [-Full]` | Sync products from Shopify | yes |
| `check-programs.ps1` | Which desktop programs are found | yes |
| `open.ps1 [page]` | Open a page, e.g. `jointlab/cast` | yes |
| `quest-usb.ps1` | Connect a Quest by cable | yes |
| `quest-wifi.ps1` | Move a Quest to Wi-Fi and connect | yes |
| `live-view.ps1 start\|stop\|status` | Live video of the slicer in the headset | yes |
| `install-startup.ps1`, `uninstall-startup.ps1` | Start at Windows logon, or stop doing so | no |

The older `.bat` and `.sh` scripts still work. `make-share-zip.ps1` zips the project for sharing.
The `Update-Forge-*.ps1` and `forge-*.ps1` files in the project root are old one-off updaters; `update.ps1` replaces them.
