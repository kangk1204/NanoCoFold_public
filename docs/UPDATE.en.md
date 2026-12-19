# Update an existing installation

Version **0.4.8rc22** keeps your jobs, results, engines and GPU settings.

In personal mode, open the **full private URL** printed in the terminal, including `#access=` and the key. It changes on restart. Keep the link private. Public MSA permission is per browser in personal mode and per account in a shared lab.

[Network and proxy help](NETWORK.md) · For a CPU-only walkthrough, use `bash install.sh --profile core --skip-system-packages`. Practice mode produces simulated data.

If an environment check is stuck in the queue, cancel only that waiting check in **Jobs & logs**. Let analyses finish. After updating, retry the check in **Environment & setup**.

## 1. Finish active jobs

In **Jobs & logs**, wait until no jobs are queued or running. If you choose to cancel one, wait for **Cancelled**. Then press **Ctrl+C** in the web server terminal. For a remote installation, do this on the server.

## 2. Get the source

Choose the method you originally used. Save any local source changes first.

**Git installation.** Run the commands below in the original source folder. The last command prints the installed source commit. For a shared installation, [set up the administrator and result access](shared-lab.en.md) after updating.

```bash
git fetch origin main
git switch --detach origin/main
git rev-parse HEAD
```

If your installation follows the `main` branch and you want to keep it there, use these commands instead.

```bash
git pull --ff-only
git rev-parse HEAD
```

Keep the tag or commit with your run notes. If Git reports an error, resolve it before continuing.

**ZIP installation.** Download the [new ZIP](https://github.com/kangk1204/NanoCoFold_public/archive/refs/heads/main.zip) and extract it into a separate folder. Open a terminal in your original installation folder. Replace the quoted path below with the new ZIP’s `update.sh`.

```bash
bash "/path/to/new-ZIP/update.sh" --installed-at "$PWD"
```

Once it reports **Update complete**, run `bash start.sh --port 18765` in the same terminal. Use the new ZIP’s updater each time. No file copying is required.

## 3. For Git installations, update and reopen the app

In the original folder, run the first command. Wait for **Update complete**, then run the second:

```bash
bash update.sh
bash start.sh --port 18765
```

Open the address printed after **NanoCoFold:** and reload the browser. To check the update without starting a job, choose **Evaluate nanobody variants → Load public example for this purpose → Review input & continue**. Under **Variant generation**, choose **Random multi-residue CDR substitutions**. You should see **CDR3 only** and **Custom CDR ranges**. If you still see the old interface, press **Ctrl+Shift+R** (**Cmd+Shift+R** on macOS).

Reopen a saved run via **Explore results → Select run**. To use the updated interface for an old report, export a new copy. If the updater cannot find the installation, return to the folder you used the first time. For a new computer, use the [installation instructions](../README.md#1-prepare-and-install).

After updating, open a saved analysis in **Explore results** and select a **?** in the candidate details. Previously downloaded HTML and ZIPs stay unchanged. To share the new explanations, export a fresh report ZIP; no new prediction is needed.

**Check the update:** open Results database and save the complete Excel table again. “MSA used (recorded)” and “Requested MSA setting” are separate columns. Blank recorded cells mean that the original result did not record that value. Existing predictions and selection criteria are unchanged; no new GPU run is required.

Approve public MSA sequence transfer once. Approval persists across single analyses, batches and reloads. It is saved per account, or per browser in personal mode. Revocation clears all personal browser approvals for this installation. Revoke it in Environment & setup. Cached and local MSA searches do not send sequences externally.

This update also fixes re-scoring of ColabFold and multi-engine results. To re-score an older analysis, first read [saved-analysis recovery](rescoring.en.md). Updating alone does not recalculate existing results.

**Verify the update.** Check for `0.4.8rc22` and your previous jobs. New environment checks show GPU wait and check time separately. Old checks show an unrecorded GPU wait.
