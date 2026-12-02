# Features and app modes registry
Status: v1 / scheduled / idea / shelved. Edit freely.

| Name | What | Status | Why it matters | Depends on | Source |
| --- | --- | --- | --- | --- | --- |
| ADMET prediction with calibrated uncertainty | Core product | v1 | Differentiator | models, calibration | spec 5-6 |
| Ensemble size selector | User trades accuracy vs time | v1 | Control; tiers | N-calibrated models | user request |
| Ranking with weights, limits, lambda slider | Prioritize best property vs least uncertain | v1 | Decision support | predictions | user request |
| Own-data hosting, exports | Measurements, PDF/SDF/CSV | v1 | Retention | accounts | spec |
| Docking prep (Vina, GNINA files) | Ligand/protein prep, boxes, sites | v1 | Workflow bridge | dockprep | spec |
| Failure explanations with confidence | Explain why a prediction/compound fails | scheduled | Trust | attribution | user |
| Companies pay to host their platform/models | Sales channel for other tools | idea | Revenue | marketplace, auth | user |
| Paid collaboration | Shared datasets, notes, fine-tuned models | scheduled | Monetization | grants, billing | user |
| Recommender learning from user preferences | Learns ranking prefs | idea | Personalization | usage data, consent | user |
| Fine-tuning on own data | Under consent | scheduled | Accuracy | training infra | user |
| MD | Prepare GROMACS inputs and analyse finished runs (`/mdprep`); Metis does not run simulations | in progress (branch md-tools: API, tests and web page done; end-to-end run still to do on the deploy image) | Setup and results report for protein-ligand MD | GROMACS, AmberTools on the host; GPU only for the user's own runs | user |
| Synthetic route planning | | idea | | | user |
| Reaction yield prediction | | idea | | | user |
| Docking runs and GPU hosting | Not just prep | idea | | GPU hosting | user |
| Glide / other engines | | idea | | licenses | user |
| Bulk uploads, throughput | Beyond 10 compounds | scheduled | | queue | user |
| API access, agent integrations | | idea | | | user |
| Literature-scanning binding-site services | | idea | | | user |
| Learned fragment attribution | Replace masking | idea | | validation G3 | user |
| Kinetic solubility, logP datasets | Data gaps | scheduled | | licenses | spec |
| Metis RL, lead optimization, manual-edit, 3D-edit modes | Hackathon features | shelved | | | hackathon |
| Experiment tracking, storage tiers | | idea | | | user |
| Email notifications, saved-or-discard runs | | idea | | | user |
| Priority queue / waitlist at spend cap | | idea | | | user |
| Institutional/SSO accounts | | idea | | | user |

NOTE for owner: this file and BACKLOG.md are public if the repo stays public; they reveal business ideas (e.g., company-hosted channel). Consider moving to private/.
