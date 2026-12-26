# Demo script

About five minutes at <https://dropbox-python.vercel.app>, on a computer. Ivan gives out the login
of the demo account; it is not written down here. The files, the bakery and the trip in it are made
up for this project.

**Prepare.** Put the sample files back, as described in the
[runbook](runbooks/demo.md#put-the-content-back). Do it before every demo: visitors share the account,
step 5 turns the shared link off, and the link works for 30 days only (the one made on 24 December
2026 until 23 January 2027).

| | Do this | Point out |
| -- | -- | -- |
| 1 | Sign in. Look at the coloured strip above the files and click one of the kinds below it. | Each file is a slice as wide as its size. The kinds filter the list. |
| 2 | Open **Lantern Bakery**. Drag any small file from your computer onto the page, or use **Upload** next to **New folder**. | The page says that the file goes to this folder, and a tray follows the upload and names the folder again. The bytes go straight to storage, not through the API. |
| 3 | Go to **Carpathians 2026**, switch to the grid and open **Ridge at dawn.jpg**. Step through with the arrow keys. | Only pictures and PDFs open here; the others offer a download. The server decides what may be shown in the browser. HTML and SVG never are, because they could run code. |
| 4 | Press Ctrl+K (⌘K on a Mac) and search for `menu`, then for `bakery`. In the menu of an item, choose **Rename** or **Move to folder**. | Search finds files and folders everywhere, whatever folder is open, and shows where each one is. |
| 5 | In the menu of **Menu.pdf**, choose **Share link**. The sample file is already shared, so choose **Copy**. Open the link in a private window. Turn it off under **Shared links** and reload. | It opens without an account. A link that was turned off, expired or never existed gets the same answer, so nobody can probe for files. |
| 6 | Move a file to trash. Open **Trash** and restore it. | It returns to its folder. After 30 days it is deleted for good. |
| 7 | Switch the theme to dark. Make the window as narrow as a phone. | Nothing scrolls sideways. |

## Then show how it was made

1. Open [PR #131](https://github.com/KurbatovIvann/Dropbox-python/pull/131), a small fix in the search.
   The controller took the task from Linear, one session wrote it, another reviewed it, and the bot
   merged it 15 minutes after opening. The checks at the bottom of the page include `qa`, `ai-review`,
   `security-review` and `merge-policy`. For a task that needed a repair, open
   [PR #126](https://github.com/KurbatovIvann/Dropbox-python/pull/126).
2. Open the [deploy runs](https://github.com/KurbatovIvann/Dropbox-python/actions/workflows/deploy.yml).
   Pick a green one and look at its steps, then the red one of 17:48 UTC on 23 December: the build failed, so visitors kept the old version.
3. Finish with [What went wrong](process.md#what-went-wrong).

## If something fails

| What you see | What to do |
| -- | -- |
| The sign-in is refused | A visitor may have changed the password. [Make a new account](runbooks/demo.md#a-visitor-changed-the-password). |
| Files are missing or strange ones are there | Put the content back (see Prepare). |
| An upload is refused | The account may have started 60 uploads within the hour. Skip step 2. |
| The sample file is not shared | The link was turned off or has expired. Choose **Create and copy link** in the same window. If that is refused, the account is a new one whose email is not marked as verified: see [the runbook](runbooks/demo.md#the-public-link). |
