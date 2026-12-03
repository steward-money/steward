# Commands

Steward has two command line programs. `steward` is the app itself, and `steward-gateway` runs the [gateway](../guides/gateway.md) that lets Ask reach Claude.

With Docker, run a `steward` command inside the running container, from the folder that holds `compose.yml`:

```
docker compose exec steward steward <command>
```

Before the first start there is no running container, so use `run --rm` instead:

```
docker compose run --rm steward steward <command>
```

`create-user`, `reset-password`, `seed-demo` and `backup` stop with "No database at … Run `steward migrate` first." rather than quietly making an empty one. `migrate` and `setup` create the database, and `serve` does too, but only in an empty data folder.

No command makes an encryption key in a data folder that already has books. Without the original `steward.key` those books would never open, so Steward stops and asks for it back.

`steward-gateway` commands run where the gateway runs. With the gateway profile in compose, that is `docker compose exec gateway steward-gateway <command>`. See the [gateway guide](../guides/gateway.md).

## steward

### `steward setup`

The first run. Makes the encryption key (at `STEWARD_KEY_FILE` if that is set), sets up the database and prints a one-time link for making the first account. The link works once, for 30 minutes. Running `setup` again closes the old link and prints a new one. With `--json` it prints one line of JSON for a program to read, `{"link": ..., "local_link": ..., "zone_set": ...}`, or `{"already": true}` and exit code 3 once an account exists; the setup window uses it. `local_link` is the same link at `http://localhost:8420`, for the computer Steward runs on. It refuses once anyone has an account. It also refuses a data folder that has books but no key.

### `steward init-key`

Creates the database encryption key if it doesn't exist yet. It refuses a data folder that has books but no key.

### `steward keygen`

Prints a new key, for `STEWARD_KEY_FILE` (a Docker secret, for example). It writes nothing.

### `steward migrate`

Creates or upgrades the directory and every book. The first run of a release that has books moves the existing sign-ins into the directory, and a backup comes first.

### `steward serve`

Runs the web app on the configured host and port.

When the data folder is empty (or missing), it first makes the encryption key and empty books, and says so. Run `steward setup` next for the link to make the first account. A folder that holds only `lost+found` counts as empty.

When the folder holds part of an install, `serve` stops and says what it found and what to do. That covers books without a key, books without `directory.db`, a key without books, and any other files (for example, a `backups/` folder copied in to restore). It never makes a key beside existing books.

### `steward create-user`

`steward create-user USERNAME EMAIL DISPLAY_NAME` adds a person to a book.

- `--book SLUG` is the book to add them to. The default is `ours`.
- `--role manager|viewer` is what they can do there. The default is `manager`.
- `--password` sets the password: at least 12 characters, and not on the list of common ones. Without it, the command asks.

### `steward paths`

Prints where the data folder, the key and the backups folder are, as `data_dir`, `key_path` and `backups_dir`. It reads settings only and opens no book and no key. `--json` prints one line of JSON; the setup window uses it.

### `steward capabilities`

Lists the commands the setup window may call on this version, so it never calls one an older image lacks. `--json` prints one line of JSON.

### `steward reset-password`

`steward reset-password USERNAME` sets a new password for that person, removes their passkeys and signs them out everywhere, which also ends their Claude Code grants. It says how many passkeys went. Without `--password`, it asks for one. The password follows the same rule: at least 12 characters, and not on the list of common ones.

`--stdin-json` is for the setup window. It reads one line of JSON, `{"username": ..., "password": ...}`, from standard input (at most 16 KB), never prompts, and answers in one line of JSON: `{"ok": true, "passkeys_removed": N}`, or `{"error": "bad_input"}`, `"no_user"` or `"weak"`. Give it no name and no `--password` with it. The password never appears in a command line.

Use it when someone is locked out. Five wrong passwords at a username or email from one device lock password sign-in at that name on that device for 15 minutes. 50 in a row from devices that haven't signed in to the account before lock it on every such device for 15 minutes, while a device that has signed in before can still try. A passkey still works during that time. [S5](../CLAIMS.md#s5) If a lockout is the only problem, waiting it out is enough. If the password is lost, run:

```
docker compose exec steward steward reset-password USERNAME
```

### `steward book create`

`steward book create NAME --manager USERNAME` makes a book when nobody can sign in to do it from Settings › Books.

- `--kind household|parent` is the kind of book. The default is `parent`.
- `--owner NAME` is an owner's name, for a parent book. A parent book takes one to eight, and the option repeats.
- `--manager USERNAME` is the first manager. It is required, and it repeats.

A household book always has Person 1, Person 2, Joint and Business.

### `steward book list`

Lists every book with its slug, kind and name, and says why it can't be opened if it can't.

### `steward book people`

`steward book people [SLUG]` lists who is in a book, oldest first, and which two a household calls Person 1 and Person 2. The default book is `ours`. It changes nothing. `--json` prints one line of JSON for a program to read; the setup window uses it to offer the password reset.

### `steward backup`

Writes an encrypted copy of the directory and of every book, and keeps the 14 newest of each. `--dir DIR` chooses where to write. The default is `STEWARD_BACKUP_DIR`, otherwise `backups` in the data folder. It never writes into a folder that holds the key. An install where nobody has an account yet isn't backed up: it says "Nothing was backed up, since nobody has an account yet." and exits 0. See [backups](../guides/backups.md).

### `steward backups`

Lists the backup runs in the backup folder, newest first, and the sets kept from before a restore. It reads names only. `--dir DIR` chooses the folder, and `--json` prints one line of JSON.

### `steward restore`

Puts back a whole backup run with this install's key: the directory and every book, with their files, from the same night. Stop Steward first (`--check` runs beside it). It refuses, and changes nothing, when a copy is missing, damaged, newer than this Steward, or doesn't open with the key. The key, the token and everything else in the data folder stay as they are. The books it replaces are kept in `replaced/<id>` in the data folder until you remove them. [S22](../CLAIMS.md#s22) See [backups](../guides/backups.md#restore-with-steward-restore).

- `--stamp STAMP` is the run to restore. The default is the newest.
- `--kept ID` puts back a kept set instead. It is copied and checked first, like a run. Once its books are back, that kept set is removed.
- `--check` says whether it would restore whole, and changes nothing.
- `--resume` finishes a restore that was cut off.
- `--dir DIR` is the backup folder. The default is `STEWARD_BACKUP_DIR`, otherwise `backups` in the data folder.
- `--json` prints one line of JSON.

### `steward restore-new-status`

`steward restore-new-status` says where a restore on a new computer stands: whether anyone has an account, whether Steward is waiting to finish one or has, and how many backups are in the restore folder. `--json` prints one line. It runs beside a running Steward and writes nothing. While a restore waits for Steward's start, or stopped partway, it opens no books: it says a restore that stopped partway as `failed` with `stuck` or `unfinished`. `journal` says whether a swap was cut off and left its journal, which is what `steward restore --resume` finishes; a restore that waits or stopped with no journal is finished by Steward's own start. Once the spare key is in the key file the restore is `done`, even if Steward stopped before it cleared its notes. The setup window asks it this way while Steward is stopped.

### `steward keep`

`steward keep` copies the books as they are into a kept set in `replaced/<id>` in the data folder, never the backup folder. Stop Steward first. The setup window runs it before an update of an install where nobody has an account yet, which isn't backed up, puts that set back if the update rolls back, and removes it when the update is done. `steward restore --kept ID` puts it back. `--json` prints one line.

### `steward remove-kept`

`steward remove-kept ID` deletes one kept set from `replaced/`. It can't be undone. It runs beside a running Steward, and refuses while a restore runs. `steward backups` lists the ids.

### `steward restore-check`

Checks that the backups restore. Each copy must open with its key, be whole, current and not empty, and every uploaded file must decrypt. A backup that holds a link, or a file that isn't a plain copy, fails as damaged, and nothing of it is read. It exits 0 when everything passed and 1 when anything failed. It never writes to the live books.

- `--dir DIR` is the backups folder to check. The default is `STEWARD_BACKUP_DIR`, otherwise `backups` in the data folder.
- `--max-age-hours N` fails the check when the newest backup is older than N hours. The default is 30.

### `steward restore-from-export`

`steward restore-from-export FILE` makes a new book from an encrypted export made in Settings › Export. It asks for the export's passphrase and never overwrites a book: the new one gets a new id and a key from this install's key.

- `--manager USERNAME` is a manager of the new book. It is required, and it repeats.
- `--name NAME` is the new book's name. The default is the old name followed by "(restored)".

### `steward sync`

Pulls the latest accounts and transactions from your banks now, for every book with a link. `--book SLUG` limits it to one book. It exits 1 if a book failed, or if the named book isn't linked. See [bank data](../guides/bank-data.md).

### `steward same-accounts`

Shows how many "Same account?" questions each household book has open. With `--check`, it also looks again for bank accounts already in the book that look like one account reached through two logins; those are asked about on Home.

### `steward seed-demo`

Loads the made-up demo household. Never run it against real data.

- `--years N` is how many years of history to make. The default is 2.
- `--seed S` is the seed. The default is 7, and the same seed makes the same data.
- `--force` seeds alongside whatever is already there.

It refuses to run when `STEWARD_ENV` is `prod`, unless `STEWARD_ALLOW_DEMO=1` is set, and it refuses a database that already has transactions.

### `steward bench`

Times the retirement engine against its budgets on this machine. It needs no database. `--runs N` is the number of timed solves (default 5) and `--histories H` is the simulated histories per solve (default 2000). It exits 1 when a budget is missed.

### `steward machine-check time`

Times the pages and a plan run on this computer, in a throwaway vault that is removed afterward, and prints one line of JSON. It never opens your books. The setup window runs it.

### `steward machine-check save`

Stores the machine check the setup window measured. It reads the JSON from the `STEWARD_MACHINE_CHECK` environment variable only, never from arguments, and refuses anything over 16 KB or not shaped like a check.

### `steward window-notice save`

Stores what the setup window found: a newer release whose signature it checked, and the day Tailscale signs phone access out. Steward connects to nothing to learn either. It reads the JSON from the `STEWARD_WINDOW_NOTICE` environment variable only, never from arguments, and refuses anything over 1024 bytes or not in the exact shape. It never prints what it was given, and a refused notice leaves the one stored before as it was.

### `steward ask`

`steward ask QUESTION --book SLUG --as USERNAME` asks Claude about a book through the gateway, as that member. `--conversation ID` continues an earlier conversation.

### `steward advisor pair`

Pairs this install with the gateway. It prints a code to give to `steward-gateway pair` on the gateway's machine, then waits. `--gateway URL` names the gateway when `STEWARD_GATEWAY_URL` isn't set. See [pairing](../guides/gateway.md#pairing).

### `steward advisor check`

Shows whether the gateway answers, and this month's spending.

### `steward advisor log`

Lists what was sent to Claude from a book, newest first. `--book SLUG` is required, `--limit N` sets how many (default 20), and `--json` prints every row with its exact JSON.

## steward-gateway

Each of these is explained in the [gateway guide](../guides/gateway.md).

### `steward-gateway serve`

Runs the gateway.

### `steward-gateway check`

Confirms that the Claude API key works with one request that asks for no answer, and shows this month's spending against the cap; `check --json` prints the result as one line of JSON, for the setup window. See [the Claude API key](../guides/gateway.md#the-claude-api-key).

### `steward-gateway set-key`

Saves the Claude API key in `gateway.env`, keeping the file's other lines. It reads one line from standard input (asking for it when you type, with nothing shown), so the key never appears on a command line or in shell history, and it never prints the key. A running gateway uses the new key on its next request. See [the Claude API key](../guides/gateway.md#the-claude-api-key).

### `steward-gateway pair`

Accepts a pairing code for the next 10 minutes. `steward-gateway pair CODE` takes one made by `steward advisor pair`. Without a code, it makes one to type into Steward; `pair --json` prints that code as one line of JSON, for the setup window. See [pairing](../guides/gateway.md#pairing).

### `steward-gateway status`

`steward-gateway status --json` prints one line of JSON: whether there is a key, whether Steward is paired, and which local models Ollama has. It is for the setup window and needs `--json`.

### `steward-gateway remove-key`

Takes the Claude API key out of `gateway.env`, keeping every other line. `--json` prints one line of JSON for the setup window. See [Turn Ask off and what stays](../guides/gateway.md#from-stewards-setup-window).

### `steward-gateway ollama-app`

`steward-gateway ollama-app --json` says whether Ollama's own app answers on this computer, and which version. It is for the setup window and needs `--json`.

### `steward-gateway pull`

`steward-gateway pull sorting --json` or `pull scans --json` downloads one of the two local models into Ollama's own app, writing its progress where `pull-status` reads it. It is for the setup window.

### `steward-gateway pull-status`

`steward-gateway pull-status --json` prints how far the last model download got. It is for the setup window and needs `--json`.

### `steward-gateway pull-cancel`

Asks a running model download to stop.

### `steward-gateway stop-chat`

Refuses all chat until `start-chat`.

### `steward-gateway start-chat`

Allows chat again after `stop-chat`.

### `steward-gateway pdf-check`

Says whether this machine can open statement PDFs for Steward. See [reading PDFs](../guides/gateway.md#reading-pdfs).

### `steward-gateway hardware`

Says what the gateway runs on now and which GPUs and NPUs this machine has, then names the next step. It only looks and installs nothing. See [Speed up the gateway with a GPU](../guides/gpu.md#find-out-what-you-have).

### `steward-gateway bench`

Times the first answer token over 20 made-up questions through the real Claude API. It spends a little, so it asks first; `--yes` skips the question.

### `steward-gateway eval categorizer`

Runs the categorizer's labelled set and times it. It runs only on this machine and sends nothing out. `--short --json` runs one batch of 50 and five single rows and prints one line of JSON, for the setup window.

- `--model NAME` is an Ollama model to try. It repeats, to compare several. The default is the gateway's `categorizer_model`.
- `--set PATH` is the labelled set to use instead of the one shipped with the gateway.

### `steward-gateway eval statements`

Runs the made-up statements through Steward's PDF reading with this machine's models.

- `--model NAME` is an Ollama text model for new layouts. It repeats. The default is `statement_layout_model`.
- `--vision-model NAME` is an Ollama vision model for scanned pages. It repeats. The default is `statement_vision_model`.

### `steward-gateway eval redaction`

Times redaction with the real models on this machine. `--short --json` runs twelve questions and three long reads and prints one line of JSON, for the setup window.

### `steward-gateway eval answers`

Asks 32 made-up questions over the demo books through the real Claude API and checks the figures. It spends a little, so it asks first; `--yes` skips the question.

### `steward-gateway mcp-grant add`

Asks for a grant from Settings › Chat › Claude Code, saves it, and prints the command that adds it to Claude Code. `steward-gateway mcp-grant add GRANT` takes the grant when you already have one.

### `steward-gateway mcp-grant list`

Lists the books Claude Code can look up from this machine.

### `steward-gateway mcp-grant remove`

`steward-gateway mcp-grant remove NAME` forgets a grant on this machine by its name, like `steward-1`. Revoke it in Settings › Chat too.
