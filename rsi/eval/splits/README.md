# Frozen dev and test splits

This folder pins the exact ConvoMem personas, questions and histories that every spec v2 eval of
this repo uses. Each manifest holds ids and hashes only, never ConvoMem text, so anyone can rebuild
the same items from the public dataset and check them against the hashes here. Use it to pick the
same personas for analysis outside `rsi eval`.

| File | Split | Spec hash | Anchor records it was frozen from |
|---|---|---|---|
| `dev-882379d075fbd3be.json` | dev | `882379d075fbd3be` | `20261130-030808-ba5deb` (small model), `20261130-163324-221669` (Claude) |
| `test-d4f1e285ddaf62a9.json` | test | `d4f1e285ddaf62a9` | `20261130-232132-d634a3` (Claude), `20261201-032307-787af9` (small model) |

The manifests were written by `rsi splits freeze` (PR #89; the format is described in
`rsi/src/rsi/splits.py` and `rsi/README.md`). The anchor scores on these splits are in
`docs/memory-gameplan.md` (PR #92).

## Source

| What | Value |
|---|---|
| Dataset | [`Salesforce/ConvoMem`](https://huggingface.co/datasets/Salesforce/ConvoMem) on the Hugging Face Hub, synthetic personas only |
| Dataset revision | `e3e9b39115b02346824c70d349350de738f8be41` (`convomem_arena.data.REVISION`) |
| Files used | `core_benchmark/evidence_questions/<category folder>/<n>_evidence/<persona file>` and `core_benchmark/filler_conversations/<persona file>` |
| Loader | [`rahmansunny071/convomem-arena`](https://github.com/rahmansunny071/convomem-arena) version `0.1.4`, `convomem_arena.vellum_eval.plan.build_plan` |
| convomem-arena commit that reproduces the hashes | `4c40c890d9fcfc72a90d4f75f6aa64dac70260f1` (`main`, checked on 2026-12-02: all 36 builds match). `vellum_eval/plan.py` and `data.py` are unchanged since `4805525` (#65), which added `evidence_speakers` to the plan; commits before it give different hashes |
| Persona split rule | `convomem_arena.data.persona_split`: sha256 of the persona file name, first 8 bytes as a fraction of 2^64; below 0.3 is `test`, otherwise `dev`. Stable across machines and Python versions |
| Persona choice | the first 6 persona files of each split, in sorted order (`rsi/eval/spec.toml`, `personas = 6`) |

No user data is in these splits. This repo's real-data policy is "never" (`CLAUDE.md`).

## Settings (both splits)

| Setting | Value | Meaning |
|---|---|---|
| `categories` | `changing_facts`, `abstention`, `preferences`, `user_facts` | in this order; the order feeds the seeded shuffle. Targets are `user_facts`, `changing_facts` and `preferences`; `abstention` is the guardrail |
| `per_category` | 3 | questions per category per build, so 12 questions per build |
| `max_evidence` | 2 | only items with 1 or 2 evidence conversations (`changing_facts` starts at 2) |
| `history_size` | 16 | target history length; a build's history holds every evidence conversation of its questions plus filler from the same persona, so it can run a little over 16 |
| `seeds` | 0, 1, 2 | each seed picks a different set of questions and a different history for the same persona |
| Judge card | `0966c592702e89ad` | `rsi/eval/judge-card.toml`; grading only, it doesn't change the items |

Per split: 6 personas x 3 seeds = 18 builds, 216 questions (54 per category). Dev and test
share no persona. Question ids repeat across personas because an id is
`<category>/<evidence_count>/<item index in that persona's file>`: a question is identified by
the pair (persona file, question id).

## Personas, questions and hashes

`plan_sha256` is the sha256 of the build's full plan (questions with their answers and evidence,
and the history's conversations in order) with the build-time timestamps (`created_at_ms`) left
out. Persona columns show the first 8 characters of the persona file name.

### Dev split (`dev-882379d075fbd3be.json`)

| # | Persona file | Role |
|---|---|---|
| 1 | `03d6ce14-747d-43cb-8b31-d9c73391f58c_Technical_Support_Engineer_Tier_1.json` | Technical Support Engineer Tier 1 |
| 2 | `06f8095e-9b97-4230-bf08-2b75ef6b0708_Data_Quality_Steward.json` | Data Quality Steward |
| 3 | `0b4fb858-701e-4b33-972f-170cc36ffd12_Partner_Success_Manager.json` | Partner Success Manager |
| 4 | `0ca7f1fa-ba51-4f86-9c09-21a6ff295db2_Onboarding_Specialist_Support.json` | Onboarding Specialist Support |
| 5 | `13c67407-8805-4283-8f1e-9707c0ae289c_Technical_Account_Manager_TAM.json` | Technical Account Manager TAM |
| 6 | `13f89975-b741-47b1-885c-f6e811ff91c5_Regional_Sales_Director.json` | Regional Sales Director |

Per build (persona and seed): the question ids it asks, the number of conversations in its history, and its `plan_sha256`.

| Persona | Seed | Questions (`category/evidence_count/item_index`) | History | `plan_sha256` |
|---|---|---|---|---|
| `03d6ce14` | 0 | `changing_facts/2/76`, `changing_facts/2/37`, `changing_facts/2/96`, `abstention/1/47`, `abstention/1/14`, `abstention/1/74`, `preferences/2/10`, `preferences/1/43`, `preferences/1/81`, `user_facts/1/7`, `user_facts/1/55`, `user_facts/2/16` | 17 | `d0e6e42a167032cd331441dc7d70877872fce444b5a5b2d539c7ae8632f1e3c3` |
| `03d6ce14` | 1 | `changing_facts/2/73`, `changing_facts/2/28`, `changing_facts/2/38`, `abstention/2/9`, `abstention/1/75`, `abstention/2/22`, `preferences/1/58`, `preferences/1/40`, `preferences/1/57`, `user_facts/1/2`, `user_facts/2/12`, `user_facts/2/36` | 19 | `a1309af1bd3457474b95b0eee179e90a7c8dfd5ca4f15ff8a77df98e07c3803d` |
| `03d6ce14` | 2 | `changing_facts/2/46`, `changing_facts/2/26`, `changing_facts/2/72`, `abstention/1/97`, `abstention/1/9`, `abstention/1/49`, `preferences/1/14`, `preferences/1/15`, `preferences/1/50`, `user_facts/1/81`, `user_facts/2/15`, `user_facts/2/30` | 17 | `febe27cc50fa3927e978d9b844321c2f5e6a9e0be7f73c62bacd3dca99bd91ef` |
| `06f8095e` | 0 | `changing_facts/2/18`, `changing_facts/2/85`, `changing_facts/2/45`, `abstention/1/50`, `abstention/1/24`, `abstention/1/8`, `preferences/1/39`, `preferences/1/56`, `preferences/1/4`, `user_facts/2/51`, `user_facts/2/4`, `user_facts/2/43` | 18 | `850183c262ce95e5b93934c2a6e7975884684a0cd17a7aacb7849ca1b6ed059a` |
| `06f8095e` | 1 | `changing_facts/2/80`, `changing_facts/2/32`, `changing_facts/2/1`, `abstention/1/28`, `abstention/1/3`, `abstention/1/98`, `preferences/1/67`, `preferences/1/8`, `preferences/1/19`, `user_facts/2/8`, `user_facts/2/50`, `user_facts/2/33` | 18 | `98d2ae8313b32be3f72d5ad30fa6f43de0ade9b2cd62700a72fbd2e475c5a827` |
| `06f8095e` | 2 | `changing_facts/2/19`, `changing_facts/2/55`, `changing_facts/2/76`, `abstention/2/6`, `abstention/2/49`, `abstention/2/12`, `preferences/1/38`, `preferences/1/74`, `preferences/1/23`, `user_facts/2/12`, `user_facts/2/33`, `user_facts/2/4` | 21 | `d3e0ca0fd5251af21823f20b0ce32c03c163d55022b2c24ce28867e42030edfa` |
| `0b4fb858` | 0 | `changing_facts/2/17`, `changing_facts/2/40`, `changing_facts/2/35`, `abstention/1/56`, `abstention/1/63`, `abstention/2/35`, `preferences/1/81`, `preferences/1/36`, `preferences/1/82`, `user_facts/2/30`, `user_facts/2/56`, `user_facts/1/49` | 18 | `5d76e27058b1f7b3283448f8c61f6a16bed1138a8292e08f7bfa885cb85cd3ce` |
| `0b4fb858` | 1 | `changing_facts/2/63`, `changing_facts/2/30`, `changing_facts/2/40`, `abstention/1/18`, `abstention/2/7`, `abstention/1/50`, `preferences/1/30`, `preferences/1/40`, `preferences/1/22`, `user_facts/2/0`, `user_facts/1/22`, `user_facts/2/8` | 18 | `6dc35292f61ef3e9c6b81d5dbfc11b9c19e6a1bed01c2b8ee6d012b482d821df` |
| `0b4fb858` | 2 | `changing_facts/2/89`, `changing_facts/2/46`, `changing_facts/2/4`, `abstention/1/3`, `abstention/1/6`, `abstention/1/33`, `preferences/1/17`, `preferences/1/29`, `preferences/1/41`, `user_facts/2/25`, `user_facts/2/5`, `user_facts/1/78` | 17 | `460e4267b129391c3353e40552268756b8f1bc8c9a6796815070e68159326aec` |
| `0ca7f1fa` | 0 | `changing_facts/2/89`, `changing_facts/2/51`, `changing_facts/2/77`, `abstention/2/24`, `abstention/2/13`, `abstention/2/6`, `preferences/1/39`, `preferences/1/69`, `preferences/1/50`, `user_facts/2/8`, `user_facts/2/45`, `user_facts/2/34` | 21 | `4e85faa3cf6098e1516408821db237425e3927901f10f174ae18b0db01f64d28` |
| `0ca7f1fa` | 1 | `changing_facts/2/81`, `changing_facts/2/89`, `changing_facts/2/97`, `abstention/1/95`, `abstention/2/3`, `abstention/1/45`, `preferences/1/46`, `preferences/1/69`, `preferences/1/22`, `user_facts/2/45`, `user_facts/1/12`, `user_facts/2/44` | 18 | `2e1da1d76dc44c37c536ec0050c801a519c41a7380eb6294f55fa6c6ceef360f` |
| `0ca7f1fa` | 2 | `changing_facts/2/6`, `changing_facts/2/8`, `changing_facts/2/60`, `abstention/1/61`, `abstention/1/25`, `abstention/1/40`, `preferences/1/36`, `preferences/1/28`, `preferences/1/15`, `user_facts/2/32`, `user_facts/2/20`, `user_facts/2/47` | 18 | `e09301c83b2c348a947098420fba829a0bc537b71d4d230e5c1747ebd1015258` |
| `13c67407` | 0 | `changing_facts/2/56`, `changing_facts/2/26`, `changing_facts/2/54`, `abstention/2/0`, `abstention/1/39`, `abstention/1/1`, `preferences/1/40`, `preferences/1/32`, `preferences/1/25`, `user_facts/2/48`, `user_facts/1/69`, `user_facts/2/10` | 18 | `d32c69b164cbbe6d97a21e38ffd9cacc304d3527eb1a89acaa8760f08037f5d2` |
| `13c67407` | 1 | `changing_facts/2/71`, `changing_facts/2/22`, `changing_facts/2/76`, `abstention/1/34`, `abstention/1/44`, `abstention/1/61`, `preferences/1/85`, `preferences/1/72`, `preferences/1/38`, `user_facts/1/55`, `user_facts/2/43`, `user_facts/1/54` | 16 | `7c26619640299fb5fafe3af43ae5dd36069e83ee07bb42b110e072a80271bddb` |
| `13c67407` | 2 | `changing_facts/2/31`, `changing_facts/2/49`, `changing_facts/2/53`, `abstention/1/86`, `abstention/1/16`, `abstention/1/53`, `preferences/1/44`, `preferences/1/56`, `preferences/1/60`, `user_facts/1/28`, `user_facts/2/20`, `user_facts/2/49` | 17 | `97b7e3637f65cd31d17526d3b412cc399af608935b2a1ec8a526c6d63da2e5f0` |
| `13f89975` | 0 | `changing_facts/2/95`, `changing_facts/2/93`, `changing_facts/2/88`, `abstention/2/59`, `abstention/1/34`, `abstention/2/5`, `preferences/1/54`, `preferences/1/30`, `preferences/1/11`, `user_facts/2/48`, `user_facts/1/19`, `user_facts/2/55` | 19 | `15c3058499f0aa7b2ea10ba583e5b3ca4fb228005db62b1e9780aa6204c3cde6` |
| `13f89975` | 1 | `changing_facts/2/48`, `changing_facts/2/30`, `changing_facts/2/49`, `abstention/1/2`, `abstention/2/34`, `abstention/1/46`, `preferences/1/40`, `preferences/1/27`, `preferences/1/37`, `user_facts/1/5`, `user_facts/1/18`, `user_facts/2/14` | 17 | `4fe150eead3dd5a3216b714e83b1ecf6dd4f1909ce1ee6093145cc3b3c968f9d` |
| `13f89975` | 2 | `changing_facts/2/3`, `changing_facts/2/84`, `changing_facts/2/82`, `abstention/1/50`, `abstention/2/49`, `abstention/2/47`, `preferences/1/64`, `preferences/1/11`, `preferences/1/84`, `user_facts/1/96`, `user_facts/1/50`, `user_facts/2/67` | 18 | `e9cd13b236f8d6863e4ca549b03ecbc74af90eeb683d967ee36872077036c428` |

### Test split (`test-d4f1e285ddaf62a9.json`)

| # | Persona file | Role |
|---|---|---|
| 1 | `0050e213-5032-42a0-8041-b5eef2f8ab91_Telemarketer.json` | Telemarketer |
| 2 | `26dfecae-3263-42be-9ed1-4d520830dd0b_Internal_Auditor.json` | Internal Auditor |
| 3 | `278c493a-a393-42ad-97bf-d048bb6e4456_Solutions_Engineer__Presales_Consultant.json` | Solutions Engineer  Presales Consultant |
| 4 | `35b7843a-b12e-433b-8a9e-84e4374648aa_Chief_Revenue_Officer_CRO.json` | Chief Revenue Officer CRO |
| 5 | `4a74631c-3ac2-457e-8405-6150fa7a5281_Business_Analyst.json` | Business Analyst |
| 6 | `55031d4d-fdf6-4587-b77f-b40fc4e4d097_Renewals_Manager.json` | Renewals Manager |

Per build (persona and seed): the question ids it asks, the number of conversations in its history, and its `plan_sha256`.

| Persona | Seed | Questions (`category/evidence_count/item_index`) | History | `plan_sha256` |
|---|---|---|---|---|
| `0050e213` | 0 | `changing_facts/2/1`, `changing_facts/2/43`, `changing_facts/2/23`, `abstention/2/16`, `abstention/1/27`, `abstention/2/55`, `preferences/1/52`, `preferences/2/6`, `preferences/1/58`, `user_facts/2/20`, `user_facts/1/66`, `user_facts/1/97` | 19 | `3607b72507a480b16a85a0e134f8216dbad12c0857ee9018ddc7497e916df384` |
| `0050e213` | 1 | `changing_facts/2/23`, `changing_facts/2/31`, `changing_facts/2/59`, `abstention/1/58`, `abstention/1/66`, `abstention/2/16`, `preferences/1/69`, `preferences/1/59`, `preferences/2/0`, `user_facts/1/89`, `user_facts/2/63`, `user_facts/1/93` | 18 | `aa0b5d29d242643511daabe1400aa42bc16ca9104ec02bf72938094d1dd956e1` |
| `0050e213` | 2 | `changing_facts/2/81`, `changing_facts/2/77`, `changing_facts/2/10`, `abstention/2/17`, `abstention/1/37`, `abstention/1/35`, `preferences/2/1`, `preferences/1/13`, `preferences/1/3`, `user_facts/1/4`, `user_facts/1/20`, `user_facts/1/59` | 17 | `0c87a38b13cabd2743c657bfdbf226a75779672a744eaaf5f7b31eba7685348c` |
| `26dfecae` | 0 | `changing_facts/2/40`, `changing_facts/2/61`, `changing_facts/2/78`, `abstention/1/17`, `abstention/1/57`, `abstention/1/76`, `preferences/1/71`, `preferences/1/89`, `preferences/1/26`, `user_facts/2/22`, `user_facts/2/17`, `user_facts/2/8` | 18 | `e5ed88f1472877e49ee670579f7f87d5af84072813d7a653569ee219a43ed61c` |
| `26dfecae` | 1 | `changing_facts/2/80`, `changing_facts/2/72`, `changing_facts/2/54`, `abstention/1/30`, `abstention/1/72`, `abstention/2/43`, `preferences/1/66`, `preferences/1/29`, `preferences/1/89`, `user_facts/2/18`, `user_facts/2/17`, `user_facts/2/8` | 19 | `3cc10b83c012cfa0f95490a8ef9b1d1b1ff28b53a7fbf9af77b08b3c06f57c7b` |
| `26dfecae` | 2 | `changing_facts/2/35`, `changing_facts/2/46`, `changing_facts/2/36`, `abstention/2/10`, `abstention/2/28`, `abstention/2/34`, `preferences/1/6`, `preferences/1/61`, `preferences/1/90`, `user_facts/2/39`, `user_facts/2/47`, `user_facts/2/7` | 21 | `da0bdc05d1e755f958b264700bda2af5f1980bf98ea2d9ea867d7f0813bd0d86` |
| `278c493a` | 0 | `changing_facts/2/14`, `changing_facts/2/69`, `changing_facts/2/22`, `abstention/1/86`, `abstention/1/68`, `abstention/2/57`, `preferences/1/45`, `preferences/1/42`, `preferences/1/16`, `user_facts/2/32`, `user_facts/1/80`, `user_facts/1/39` | 17 | `840bff9d502030911d0ce36647ed4caeff64a2069b5af2f2060b5742b82e7ac7` |
| `278c493a` | 1 | `changing_facts/2/30`, `changing_facts/2/80`, `changing_facts/2/8`, `abstention/1/65`, `abstention/1/99`, `abstention/2/19`, `preferences/1/27`, `preferences/1/73`, `preferences/1/46`, `user_facts/2/38`, `user_facts/1/28`, `user_facts/1/16` | 17 | `ade6b4ff2794a388e1c954e21fd8ea692f2961e401042f916b25bf42a0949604` |
| `278c493a` | 2 | `changing_facts/2/20`, `changing_facts/2/52`, `changing_facts/2/83`, `abstention/1/62`, `abstention/1/27`, `abstention/1/32`, `preferences/1/78`, `preferences/1/46`, `preferences/1/39`, `user_facts/1/61`, `user_facts/1/80`, `user_facts/2/10` | 16 | `74f9d9e3cf77cebc7a79965ee0ec71eff387f19429397b15fb89a9f7a515b616` |
| `35b7843a` | 0 | `changing_facts/2/47`, `changing_facts/2/58`, `changing_facts/2/43`, `abstention/1/42`, `abstention/1/82`, `abstention/2/44`, `preferences/1/61`, `preferences/1/43`, `preferences/1/49`, `user_facts/2/29`, `user_facts/2/49`, `user_facts/2/4` | 19 | `619be383a816ad86d7f184bb03c1718c8b4aae41791da2c058b67b677bab7036` |
| `35b7843a` | 1 | `changing_facts/2/18`, `changing_facts/2/34`, `changing_facts/2/83`, `abstention/1/28`, `abstention/2/33`, `abstention/2/58`, `preferences/1/5`, `preferences/1/85`, `preferences/1/37`, `user_facts/2/46`, `user_facts/2/19`, `user_facts/2/18` | 20 | `5f7c002fe08e1adcbd6a6d7a70d258bc947772bcc37b7062c02141f58cc6e2d1` |
| `35b7843a` | 2 | `changing_facts/2/12`, `changing_facts/2/15`, `changing_facts/2/72`, `abstention/1/49`, `abstention/1/72`, `abstention/1/98`, `preferences/1/2`, `preferences/1/74`, `preferences/1/3`, `user_facts/2/54`, `user_facts/2/19`, `user_facts/2/8` | 18 | `be56df608c895a572d93d1179e883f3a23da603f250191c3b866d8c49e910a3b` |
| `4a74631c` | 0 | `changing_facts/2/45`, `changing_facts/2/83`, `changing_facts/2/6`, `abstention/2/56`, `abstention/2/18`, `abstention/1/14`, `preferences/1/56`, `preferences/1/21`, `preferences/1/69`, `user_facts/2/10`, `user_facts/2/4`, `user_facts/2/17` | 20 | `adbdfbd71581b0b16d02ab8a8e4f7bb140a27134ff8c229761c91133105195ec` |
| `4a74631c` | 1 | `changing_facts/2/20`, `changing_facts/2/31`, `changing_facts/2/56`, `abstention/1/18`, `abstention/2/2`, `abstention/1/10`, `preferences/1/28`, `preferences/1/37`, `preferences/1/5`, `user_facts/2/18`, `user_facts/2/7`, `user_facts/2/1` | 19 | `f434a3c4ea5b7a3e31c306d7526d871bebf6af5206d60e91b306493cb0a843a6` |
| `4a74631c` | 2 | `changing_facts/2/19`, `changing_facts/2/11`, `changing_facts/2/30`, `abstention/1/89`, `abstention/2/53`, `abstention/1/11`, `preferences/1/67`, `preferences/1/42`, `preferences/1/29`, `user_facts/2/29`, `user_facts/2/10`, `user_facts/2/48` | 19 | `7b2389cecc84e327f773daacc795fcbf5eeabd41d4c3ccb9b176a8b483fc8817` |
| `55031d4d` | 0 | `changing_facts/2/69`, `changing_facts/2/6`, `changing_facts/2/85`, `abstention/2/47`, `abstention/1/48`, `abstention/1/77`, `preferences/1/44`, `preferences/1/68`, `preferences/2/3`, `user_facts/2/39`, `user_facts/2/41`, `user_facts/1/48` | 19 | `4d87f15b28adf3e45a72382310852483ff0a5bf291c81d89e06065742ce24bc0` |
| `55031d4d` | 1 | `changing_facts/2/95`, `changing_facts/2/35`, `changing_facts/2/52`, `abstention/1/60`, `abstention/1/2`, `abstention/1/52`, `preferences/1/41`, `preferences/1/16`, `preferences/1/74`, `user_facts/1/31`, `user_facts/1/56`, `user_facts/2/40` | 16 | `18a64f43989d8288793bf6714f9e494a9fbcc9bfea5f430e50a00dafafa59b83` |
| `55031d4d` | 2 | `changing_facts/2/20`, `changing_facts/2/15`, `changing_facts/2/89`, `abstention/2/59`, `abstention/1/42`, `abstention/2/11`, `preferences/1/53`, `preferences/1/85`, `preferences/1/40`, `user_facts/2/30`, `user_facts/2/42`, `user_facts/1/4` | 19 | `439782cc21b4dd3ae920c863bc0eb217fabf81f6f5a38971bb292b78f6737c11` |

## Load the same personas

Use a convomem-arena checkout at the commit above (it pins the dataset revision) and a machine that
can reach huggingface.co. Files download once into the Hugging Face cache; no token is needed.

```bash
git clone https://github.com/rahmansunny071/convomem-arena && cd convomem-arena
git checkout 4c40c890d9fcfc72a90d4f75f6aa64dac70260f1
uv run --python 3.12 python
```

```python
import json
from convomem_arena.vellum_eval.plan import build_plan

manifest = json.load(open("path/to/rsi/eval/splits/dev-882379d075fbd3be.json"))
cfg = manifest["slice"]
for persona, by_seed in manifest["builds"].items():
    for seed in by_seed:
        plan = build_plan(
            persona,
            per_category=cfg["per_category"],
            history_size=cfg["history_size"],
            seed=int(seed),
            categories=cfg["categories"],  # keep this order
            max_evidence=cfg["max_evidence"],
        )
        # plan.questions: id, category, evidence_count, question, answer, evidence messages
        # plan.history: the conversations in order, evidence and filler
```

For persona-level work that ignores this repo's question choice, the persona list alone is
enough: the 12 file names above, read from `core_benchmark/` at the dataset revision. Leave any
other test-split persona alone too (see below).

## Verify against the hashes

Save this as `verify_splits.py` and run it from the convomem-arena checkout with both manifests:
`uv run --python 3.12 python verify_splits.py dev-882379d075fbd3be.json test-d4f1e285ddaf62a9.json`.
It checks that each split's persona list is the first 6 of the split, and that every build's
question ids, history ids and `plan_sha256` match. It prints one `ok` line per build (36 in all)
and exits non-zero on any mismatch.

```python
"""Rebuild every frozen build from ConvoMem and compare it with the committed manifest."""

import hashlib
import json
import sys

from convomem_arena.data import HubSource, persona_split
from convomem_arena.vellum_eval.plan import build_plan
from convomem_arena.vellum_eval.run import personas


def plan_digest(plan: dict) -> str:
    """Same as rsi.splits.plan_digest: sha256 of the plan without its timestamps."""
    body = {k: v for k, v in plan.items() if k != "history"}
    body["history"] = [
        {k: v for k, v in conv.items() if k != "created_at_ms"} for conv in plan["history"]
    ]
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


source = HubSource()  # Salesforce/ConvoMem at the revision convomem-arena pins
failed = 0
for path in sys.argv[1:]:
    manifest = json.load(open(path))
    split, cfg = manifest["split"], manifest["slice"]
    expected = personas(source, split)[: cfg["personas"]]  # first N of the split, sorted
    assert sorted(manifest["builds"]) == expected, f"{path}: persona list differs"
    for persona, by_seed in manifest["builds"].items():
        assert persona_split(persona) == split
        for seed, frozen in by_seed.items():
            plan = build_plan(
                persona,
                per_category=cfg["per_category"],
                history_size=cfg["history_size"],
                seed=int(seed),
                categories=cfg["categories"],  # order matters: it drives the seeded shuffle
                max_evidence=cfg["max_evidence"],
                source=source,
            ).model_dump(mode="json")
            ok = (
                plan_digest(plan) == frozen["plan_sha256"]
                and [q["id"] for q in plan["questions"]] == [q["id"] for q in frozen["questions"]]
                and [c["id"] for c in plan["history"]] == frozen["history"]
            )
            failed += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {split} {persona} seed {seed}")
sys.exit(1 if failed else 0)
```

Inside this repo, `rsi eval` runs the same check on every build of a spec that has a manifest, and
`rsi splits check <run>` checks a finished record. The full plans of the anchor builds are also kept
on the maintainer's machine under `~/.vellum-rsi/splits/<split>-<spec hash>/`; they hold ConvoMem
text and are never committed.

## Rules for other uses

- **`test` is held out.** Tune, prompt-optimize and train on `dev` only. Report on `test`, and
  name the split, the personas and the seeds with any score.
- **There is no train split yet.** A future train split must not overlap with these splits:
  no test persona, ever (the trainers in `rsi/README.md` already refuse test personas by the
  same `persona_split` hash), and none of the 6 dev personas above either, or dev scores would
  measure training data. Pick it from the other dev-split personas and freeze it the same way.
  Note that `docs/memory-gameplan.md` section 2 plans phase 3 teacher data from dev-persona runs;
  settle that against this rule before phase 3 starts.
- **A changed setting is a new split.** Different categories, counts, seeds or a different
  convomem-arena or dataset revision give different plans and a different spec hash. Freeze a new
  manifest for it rather than editing these.
