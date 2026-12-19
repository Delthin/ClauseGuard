# ClauseGuard

## Purpose
ClauseGuard compares versioned requirements with a local code repository, proposes evidence-backed changes, independently verifies them and lets the owner review and adopt the result. Static source review is the default for connected repositories: arbitrary versioned requirements drive source-grounded findings, repairs, independent review and explicit human decisions. Web accessibility is an optional automated domain.

## Workflow
A user connects a local Git repository or uploads an HTML snapshot. A project keeps its identity across snapshots and records the actual Git commit, branch, dirty state and selected-content digest. Credentials, dependencies and generated directories are excluded. Local web assets and original tests accompany the snapshot.

For static review, the user selects repository files or directories and imports a named/versioned Markdown or text requirement document. Existing Python unittest or Node built-in tests are optional and must be explicitly configured. Browser review instead selects HTML entry points and versioned axe-core rules. Scope confirmation binds all selected files, rules, user obligations and runtime commands before source is sent to the configured model.

Four independent openJiuwen ReActAgent sessions inspect, repair/self-test, independently review and report. Only the repairer writes or executes in the disposable workspace. The inspector must read paginated actual DOM failure evidence and assess every imported obligation with exact original source spans or concrete missing evidence.

## Verification
Static review traces implementation, callers, APIs and build configuration without starting the reviewed project. No project code executes unless a test command was confirmed. Source approval and automatic verification remain distinct. In browser mode, the host uses the pinned axe-core 4.11.0 engine in real Microsoft Edge. Pages and local resources come only from the confirmed snapshot; IP network is denied. Browser profiles are disposable and inherit no credentials. A runtime probe verifies outside-file read/write and IP network denial. The final DOM must retain original visible content, form behavior, links and image sources. Original tests and binary assets are protected.

The host runs user-confirmed project tests; automated web modes also run snapshot Python tests. An empty or skipped-only suite is not a pass. Model self-tests, host acceptance, independent review and human decisions remain separate facts. Unsupported legal applicability and context-dependent judgments remain explicitly human-reviewed. For source reviews with a confirmed test runtime, the host executes the same new test files on separate original and final copies. It pairs case identities and separates reproduced assertion failures from unchanged passes and execution errors. Reports and the adoption summary expose gaps by obligation.

## Adoption and repeated use
A human can inspect every file in the approved complete patch before explicitly applying it. The original repository must still match the reviewed content and Git commit. Backups and an adoption record allow reversal; later user edits block automatic reversal. ClauseGuard does not stage, commit, push or create an upstream PR.

Project history groups real runs and visibly marked replays. Refresh creates a new scope confirmation from current code; users can revise standards and testing configuration. Comparisons distinguish new, continuing and no-longer-observed findings only for matching requirement content/versions and actual common coverage in completed reviews. Dropped scope and failed runs never imply resolution. User clause decisions retain the source/document versions and can be exported alongside original observations; original model reports remain unchanged. An adopted regression with at least one reproduced defect may be rerun locally after confirming the current selected-file digests. The test files must still match the adopted patch. A local rerun never changes the original approval.

## Supported environment and limits
Static reviews require the model service and bounded UTF-8 source snapshots, not a sandbox or browser. Code execution requires verified macOS Seatbelt; browser checks additionally require Microsoft Edge. Local Git scans and executable snapshots contain at most 512 files and 8 MiB, with individual files bounded at 512 KiB. The separate public service accepts static text snapshots of up to 12,000 files, 64 MiB in total and 2 MiB per file. Its visitors bring a temporary model key. It never runs uploaded code or adopts patches. Optional browser review selects 1–16 directly runnable HTML pages without installers, a build server or external services. Build-dependent applications can still be reviewed statically; deployment and runtime gaps are explicit.

## Product principles
- Deliver the user's complete review, validation and adoption workflow rather than a fixed demonstration case.
- Keep source provenance, automated technical checks, model observations and human decisions distinct.
- Preserve originals and truthful failures; never invent calls, findings, coverage or passing tests.
- Keep the local workbench keyboard-operable, model configuration private and permissions minimal.
