# Demo script

About five minutes at <https://dropbox-python.vercel.app>, on a computer. Ivan gives out the login
of the demo account; it is not written down here. The files, the bakery and the trip in it are made
up for this project.

> **Step 5 does not work yet (23 December 2026, 19:05 UTC).** The demo account exists with its
> sample files, but its email is not marked as verified, so it cannot create a link. Until that is
> done as in the [runbook](runbooks/demo.md#the-public-link), skip step 5.

**Prepare.** Put the sample files back, as described in the
[runbook](runbooks/demo.md#put-the-content-back). Do it again after each demo, because visitors
share the account.

| | Do this | Point out |
| -- | -- | -- |
| 1 | Sign in. Look at the coloured strip above the files and click one of the kinds below it. | Each file is a slice as wide as its size. The kinds filter the list. |
| 2 | Open **Lantern Bakery**. Drag any small file from your computer onto the page. | The file lands in the open folder, and a tray follows the upload. The bytes go straight to storage, not through the API. |
| 3 | Go to **Carpathians 2026**, switch to the grid and open **Ridge at dawn.jpg**. Step through with the arrow keys. | Only pictures and PDFs open here; the others offer a download. The server decides what may be shown in the browser. HTML and SVG never are, because they could run code. |
| 4 | Search for `menu`. In the menu of an item, choose **Rename** or **Move to folder**. | Search looks in all folders and says where each file is. |
| 5 | In the menu of **Menu.pdf**, choose **Share link**. The sample file is already shared, so choose **Copy**. Open the link in a private window. Turn it off under **Shared links** and reload. | It opens without an account. A link that was turned off, expired or never existed gets the same answer, so nobody can probe for files. |
| 6 | Move a file to trash. Open **Trash** and restore it. | It returns to its folder. After 30 days it is deleted for good. |
| 7 | Switch the theme to dark. Make the window as narrow as a phone. | Nothing scrolls sideways. |

## Then show how it was made

1. Open [PR #73](https://github.com/KurbatovIvann/Dropbox-python/pull/73), the download API. An
   agent picked the task in Linear and wrote it; three other sessions tested and reviewed it.
   The checks at the bottom of the page include `qa`, `ai-review`, `security-review` and
   `merge-policy`.
2. Open the [deploy runs](https://github.com/KurbatovIvann/Dropbox-python/actions/workflows/deploy.yml).
   Pick a green one and look at its steps, then the red one of 17:48 UTC on 23 December: the build failed, so visitors kept the old version.
3. Finish with [What went wrong](process.md#what-went-wrong).

## If something fails

| What you see | What to do |
| -- | -- |
| The sign-in is refused | A visitor may have changed the password. [Make a new account](runbooks/demo.md#a-visitor-changed-the-password). |
| Files are missing or strange ones are there | Put the content back (see Prepare). |
| An upload is refused | The account may have started 60 uploads within the hour. Skip step 2. |
| There is no link to share | The demo account's email is not marked as verified: see [the runbook](runbooks/demo.md#the-public-link). |
