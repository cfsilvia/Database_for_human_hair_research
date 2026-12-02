# Guided Hair Project recruitment

## Install and open

On the lab's Windows PC, extract the ZIP into the existing Hair Project repository. The folder contains both `recruiment_scripts` and `scripts`. Put `recruitment_gui.pyw` directly in that folder and merge the ZIP's `recruiment_scripts` folder into the existing one. Replace the matching Python files when prompted.

Double-click `recruitment_gui.pyw`. You can also open **Anaconda Prompt** and run the following, using your actual project path if it differs:

```bat
cd /d D:\Database_for_human_hair_research
conda activate hair_database
python recruitment_gui.pyw
```

The workflow uses the lab's classic Outlook profile, desktop Excel, current OneDrive files, and existing SmartSurvey setup.

## Run the workflow

- **Run next step** runs one stage and waits. **Activity** shows what that stage did.
- **Run all checks** advances through the stages and pauses when there are messages to review.
- **Send questionnaires automatically in Run all** also sends eligible questionnaire emails after you confirm the setting. First replies still require your review in Outlook. The consent check detects filled PDF fields. Review any separate eligibility answers in the inbox yourself.

## Review messages

Select a message to see its recipient, subject and body. Step 2 prepares replies in the original Outlook conversation and attaches the consent form. Choose **Open in Outlook** to edit a first reply and click **Send** there. Use **Refresh list** to see the remaining drafts.

For questionnaires, choose **Send selected** or **Send all shown**. **Continue** leaves any remaining messages pending. The questionnaire 1 preparation step assigns participant numbers and saves them in the tracker before you review the emails. Successfully submitted questionnaire 1 emails are recorded in the report and their send dates are added to the tracker.

If a step stops, check **Activity**. Before retrying a send that Outlook could not confirm, check Outlook's Outbox and Sent Items.
