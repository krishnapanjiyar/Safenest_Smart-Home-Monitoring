# Contributing to SafeNest

Each teammate owns one component folder. Work inside your own folder, on a
feature branch, and merge through a pull request.

**No one commits directly to `main`.** Every change reaches `main` through a
reviewed PR.

## Workflow

### 1. Clone the repo

```bash
git clone https://github.com/krishnapanjiyar/Safenest_Smart-Home-Monitoring.git
cd Safenest_Smart-Home-Monitoring
```

### 2. Go to your component folder

| Folder | Owner |
|--------|-------|
| `safenest-f1/` | Nikhil Raj Singh |
| `safenest-f2/` | Charan Sai Gandham |
| `safenest-f3/` | Kunal Keshav Singh Sahni |
| `safenest-f4/` | Krishna Panjiyar |

```bash
cd safenest-f1   # use your own folder
```

If your folder doesn't exist yet, create it and add a `README.md` that explains
how to run your component.

### 3. Create a feature branch

Start from an up-to-date `main`:

```bash
git checkout main
git pull origin main
git checkout -b f1/short-description   # e.g. f2/device-registration
```

Prefix the branch with your component (`f1/`, `f2/`, `f3/`, `f4/`) so it's
clear whose work it is.

### 4. Commit and push

```bash
git add <files>
git commit -m "F1: add device status widget"
git push -u origin f1/short-description
```

- Keep commits focused, and start each message with your component tag.
- Don't commit secrets or build output: `.env`, `.tokens`, `.venv/`,
  `node_modules/`, `*.dump` and recordings are already in `.gitignore`.
  Commit a `.env.example` instead of a real `.env`.

### 5. Open a pull request into `main`

- Open a PR from your branch into `main` on GitHub.
- Describe what changed and how you tested it.
- Get at least one teammate to review it before merging.
- If your change touches another component's folder or a shared contract
  (API shape, ports, compose file), tag that component's owner on the PR.

### Keeping your branch current

```bash
git fetch origin
git rebase origin/main   # or: git merge origin/main
```
