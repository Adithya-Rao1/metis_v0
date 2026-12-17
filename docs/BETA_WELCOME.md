# Welcome to the Metis beta (DRAFT for the owner, not yet approved)

> **Draft.** The owner must read, edit and approve this text before it is sent to anyone. It makes no legal statement; the
> terms, privacy policy and disclaimer you accept at sign-up are the only binding text (and are themselves drafts until
> reviewed by counsel). Nothing here is sent by the application: invitations go out from you.

Hello,

You are invited to try Metis, an early, invite-only beta. To create an account, go to `https://<METIS_DOMAIN>/auth.html` and
sign up with **this exact email address**. We send a verification link to it; it expires after 24 hours. If nothing arrives,
check your spam folder, then write to us.

## What works

- **ADMET predictions** for three properties: **LogD**, **KSOL** (kinetic solubility) and **MPPB** (mouse plasma protein
  binding). Add compounds to a project, run a prediction and see each estimate with its uncertainty.
- **Docking prep**: prepares a ligand, a protein and a binding site for docking, and writes input files. It does not run docking.
- **MD prep**: prepares a molecular dynamics bundle from a protein and a ligand, and analyses a trajectory you upload.
  Running the simulation on our server is not available. Metis does not look anything up online: **upload your structure
  file** (a PDB code alone is not fetched), and when the preparation includes a ligand, **enter the ligand's SMILES** in the
  Ligand SMILES box. Without it the job fails with "Fetching from RCSB is not enabled on this server".
- **Your data**: you can download an export of your account data and delete your account from the account page.

## What does not work, or is not here

- No other properties or models, no molecule generation and no Lead Studio.
- Predictions are **estimates from a model, not measurements.** They can be wrong, especially for compounds unlike the
  training data (the models were trained on public data that is dominated by particular chemical series). Do not use them as the
  sole basis for any decision, and confirm anything important in the lab.
- MD prep results come from a single run without replicates; treat wording such as "looks stable" as a hint, not a result.
- Fetching a structure by PDB ID may be switched off; if so, upload a file instead.

## Your data and how long we keep it

- **MD prep jobs** (the files you upload and the results) are deleted automatically **14 days** after they are created, and
  immediately when you delete your account. Download what you want to keep.
- Deleting your account removes your projects, compounds, predictions and notes straight away. Encrypted backups that still hold
  them are rotated out within about four weeks.
- The data export does not include MD prep jobs.

## Things to expect

- It is a beta: features, results and availability may change, and the service may be down without notice.
- A session lasts 10 hours, then you sign in again.
- Some actions are rate limited (for example docking prep and sign-up); wait a few minutes if you see a "too many requests" message.

## Tell us what you find

Please send bugs, confusing screens and wrong results to **adithya_rao@outlook.com**. Do not email structures or data you
cannot share. We read every message, but we cannot promise a reply time.

Thank you for helping,
Adithya Rao
