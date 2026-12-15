# SelfDevPlugin
The SelfDevPlugin is a powerful tool for developers working within the Sepian workspace. It provides functionality for reading, searching, proposing edits, and running tests on files.

### Commands
* `list_files`: Lists all files in the Sepian workspace.
* `read_file`: Reads the contents of a file.
* `search_code`: Searches for specific code within files.
* `propose_edit`: Proposes an edit to an existing file or creates a new file.
* `run_test`: Runs a test on a file.

### Usage
To use the SelfDevPlugin, simply call the desired command with the relevant arguments. For example:
* To list all files in the Sepian workspace, call `list_files`.
## Git

Approved edits are committed automatically (`git_commit`, default on) when
the edited file lives inside a git work tree. Only the edited path is
committed (`git commit --only`), so anything you already had staged stays
staged and out of Adam's commit. The commit subject is the rationale passed
to `propose_edit` / `write_file`; the body records the file and edit id.
Results carry `git: {committed, commit, subject}` or
`git: {committed: false, reason}`.

Nothing is ever pushed, and a missing repo / dirty index / failing hook is
reported as `committed: false` without making a successful edit look failed.
Set `"git_commit": false` to turn this off.
