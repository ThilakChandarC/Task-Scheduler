# GitHub Actions setup: automatic daily booking

Runs the gym booker on GitHub's servers, so your PC doesn't need to be on at midnight.

## How it works

GitHub's scheduler only understands UTC, but Berlin midnight is 23:00 UTC in winter and 22:00 UTC in summer. So the workflow has two daily triggers at **23:23 Berlin time** (one per season), and a gate step runs only the matching one. It then waits until 23:59:30, starts the script in prewarm mode, and the booking click goes out at **00:00:01**.

- **State between runs:** GitHub runners are wiped after every run, so the booking history (SQLite database and `results.jsonl`) is saved to a branch called `state`. The workflow creates it by itself. Without it, the "already booked" check wouldn't work.
- **Manual actions:** the *Run workflow* form offers `dry-run`, `book-now` and `resolve`.
- **Logs and screenshots:** kept for 7 days as a downloadable artifact on each run.

## Setup

### 1. Create a private repository

On github.com, click **New repository**, name it `gym-booker`, set it to **Private**, leave "Add a README" unticked, and create it.

It must be private because the results files contain your name, email and membership ID.

### 2. Put the workflow file in place

In PowerShell:

```powershell
cd D:\script
mkdir .github\workflows
move gym-booker.yml .github\workflows\gym-booker.yml
```

### 3. Push the code

Replace `YOUR-USER` with your GitHub username:

```powershell
git init -b main
git add .
git status
```

In the `git status` list, make sure there is **no** `config.toml`, `data\` or `.venv\`. If any is listed, stop and check `.gitignore`. Then:

```powershell
git commit -m "Gym booker"
git remote add origin https://github.com/YOUR-USER/gym-booker.git
git push -u origin main
```

### 4. Add the five secrets

In the repository, go to **Settings → Secrets and variables → Actions → New repository secret**. Add these names exactly, with the values from your `config.toml`:

| Name | Value |
|---|---|
| `BOOKING_URL` | the full appointment URL |
| `CUSTOMER_FIRST_NAME` | Thilak Chandar |
| `CUSTOMER_LAST_NAME` | Chandrasekar |
| `CUSTOMER_EMAIL` | thilakchandar.tc@gmail.com |
| `MEMBERSHIP_ID` | THCHA000143 |

### 5. Allow the workflow to save state

Go to **Settings → Actions → General → Workflow permissions**, choose **Read and write permissions**, and click Save. Also confirm Actions is enabled for the repository.

### 6. Test with a dry run

Go to the **Actions** tab → **gym-booker** → **Run workflow** → action `dry-run` → **Run workflow**. It takes about 2 minutes.

- **Success:** the run turns green and its log shows `"booking_status": "DRY_RUN"`.
- **Check the screenshot:** download the `booker-…` artifact at the bottom of the run page and open the screenshot. It should show the booking form filled in.

### 7. Check the first real night

The next morning, open the Actions tab and look at the run from around 23:23.

- Open its log for the result JSON.
- Or open the `state` branch and look at `results.jsonl`.

Check again after a couple of nights.

### 8. Turn on failure emails

In your GitHub notification settings, enable Actions notifications ("Failed workflows only"). A `FAILED` or `VERIFY_REQUIRED` result makes the run fail, so you get an email.

## Day to day

| Need | What to do |
|---|---|
| Book right now | Actions → gym-booker → Run workflow → action `book-now` |
| A run ended as `VERIFY_REQUIRED` | Check your confirmation email, then Run workflow → action `resolve`, fill in `resolve_date` and set `resolve_status` to CONFIRMED or REJECTED |
| You booked by hand | Use `resolve` with status CONFIRMED and fill in `resolve_time`, so the script doesn't add a second booking that day |
| Check history | Open `results.jsonl` on the `state` branch |

## Limitations

- **Timing isn't guaranteed.** GitHub sometimes starts scheduled jobs late, or skips them under load. The 37-minute head start covers typical delays. If a run starts after midnight, it books immediately (up to 20 minutes late). Past that it's skipped, which is better than booking an hour late.
- **Google may block GitHub's servers.** The runners are in data centres, which Google's reCAPTCHA is sometimes stricter with. The dry run in step 6 is your first check. If real runs later end in `FAILED … CAPTCHA`, the script stops and you book by hand.
- **Usage:** each run is about 40 minutes, mostly waiting, so roughly 1,200 minutes a month. That should fit the free plan's private-repository allowance (2,000 minutes a month, as I understand it), but check your plan. Starting the trigger later, for example at `:43` instead of `:23`, cuts the usage but leaves less margin for delays.
- **Unconfirmed success detection.** The confirmation screen is still untested against a real booking, so a real success could show up as `VERIFY_REQUIRED`. Check the email and use `resolve` if that happens.
