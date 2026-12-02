# Hair Project recruitment

Copy the updated files into the existing `recruiment_scripts` folder of the Hair Project checkout on the lab's Windows PC. Use the same Windows account, Python environment, classic Outlook profile, and OneDrive files that already work with the individual scripts. Keep the existing Excel report so the workflow can carry forward its progress. The SmartSurvey step uses the project's existing `scripts/test_smartsurvey_api.py` and its credentials.

## First run

From the repository root in the VS Code terminal, run:

```powershell
python .\recruiment_scripts\run_hair_project_recruitment.py --draft-limit 1
```

If there is an eligible new inquiry, this saves up to one first reply under **Drafts** in your classic Outlook profile. It also updates the recruitment report and checks for consent and survey progress. It previews participant additions and questionnaire sends for this test run.

Open the draft and check the original inquiry, recipient, greeting, consent PDF, and **From** address. The draft is a reply in the original Outlook conversation. Add a personal sentence when the sender asked a specific question. Click **Send** yourself after reviewing the draft. Once the message appears in **Sent Items**, run the command again and check that the same address is marked **First email sent** in `Hair_Project_Unlisted_Emails.xlsx`. A deleted draft stays skipped. A reply prepared manually can still be tracked using the standard subject `מחקר השיער במכון ויצמן למדע`.

## Enable the full workflow

```powershell
python .\recruiment_scripts\run_hair_project_recruitment.py --send-questionnaires
```

First replies still go to **Drafts** for you to review and send. This option also adds participants to the tracker when the existing consent checker detects completed fields in the PDF. It verifies the participant number and personal link before sending questionnaire 1. Once SmartSurvey reports questionnaire 1 complete, it verifies the questionnaire 2 link and sends questionnaire 2 with the Calendly link. The existing consent checker looks for filled PDF fields. It does not interpret answers to the eligibility questions in email text, so enable automatic questionnaires only if that matches your lab workflow.

Add `--export-new-inquiries` if you also use the separate `New_Inquiries.xlsx` export and its configured folder is available.

### People at different stages

Each run checks all stages. For example, it can draft a first reply for one person, send questionnaire 1 to another person whose consent was detected, and send questionnaire 2 to several people who completed questionnaire 1. A participant who is still waiting for consent or has an incomplete questionnaire does not hold up the other participants. The workflow keeps prior progress in the Excel report and checks the send logs on each run.

## Schedule it on the lab PC

Once the command works manually, create a task in **Windows Task Scheduler** under the same Windows account.

1. In **General**, choose **Run only when user is logged on**.
2. In **Triggers**, create a daily trigger and repeat it every 15 minutes, or use your preferred interval.
3. In **Actions**, select **Start a program**. Use the full path to the same `python.exe` as the manual test. Set **Add arguments** to the quoted full path of `run_hair_project_recruitment.py` followed by the options you tested. Set **Start in** to the Hair Project repository folder.
4. In **Settings**, select **Do not start a new instance** if a run is already active. Run the task once and verify the result with Outlook and the report.

[Microsoft Task Scheduler logon types](https://learn.microsoft.com/windows/win32/taskschd/taskschedulerschema-logontype-principaltype-element) · [Microsoft Task Scheduler instance settings](https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-multipleinstancespolicy-settingstype-element)
