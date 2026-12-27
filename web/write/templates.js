window.HOMOWRITE_TEMPLATES = [
  {
    id: 'blank',
    name: 'Blank document',
    desc: 'Start from an empty page',
    accent: '#64748b',
    html: ''
  },
  {
    id: 'letter',
    name: 'Business letter',
    desc: 'Formal letter with address block',
    accent: '#3b82f6',
    html: `<p style="text-align: right">[Your Name]<br>[Street Address]<br>[City, State ZIP]<br>[Email] · [Phone]</p>
<p>[Date]</p>
<p>[Recipient Name]<br>[Company]<br>[Street Address]<br>[City, State ZIP]</p>
<p>Dear [Recipient Name],</p>
<p>I am writing to [state the purpose of your letter]. [Add one or two sentences of background.]</p>
<p>[Explain the details, the reason for writing, and what you would like to happen next.]</p>
<p>Thank you for your time and consideration. I look forward to your reply.</p>
<p>Sincerely,<br><br>[Your Name]</p>`
  },
  {
    id: 'cover',
    name: 'Cover letter',
    desc: 'Short letter for a job application',
    accent: '#0ea5a4',
    html: `<p>[Your Name]<br>[Email] · [Phone]<br>[City, State]</p>
<p>[Date]</p>
<p>Hiring Manager<br>[Company Name]<br>[Company Address]</p>
<p>Dear Hiring Manager,</p>
<p>I am applying for the [Job Title] position at [Company Name]. [Say why this role and this company interest you.]</p>
<p>[Describe one or two relevant achievements. Use numbers where you can.]</p>
<p>[Explain how your skills match the main needs of the role.]</p>
<p>Thank you for your time. I would be glad to discuss how I can help your team.</p>
<p>Sincerely,<br><br>[Your Name]</p>`
  },
  {
    id: 'resume',
    name: 'Resume',
    desc: 'Clean one-page CV layout',
    accent: '#6366f1',
    html: `<h1 style="text-align: center; margin-bottom: 2px">[Your Name]</h1>
<p style="text-align: center">[Job Title] · [City, State]<br>[email] · [phone] · [linkedin.com/in/you]</p>
<hr>
<h2>Professional Summary</h2>
<p>[Two or three lines that say who you are, what you do well, and the value you bring.]</p>
<h2>Experience</h2>
<p><strong>[Job Title]</strong> — [Company], [City, State]<br><em>[Month Year] – Present</em></p>
<ul>
  <li>[Achievement or duty. Start with a strong verb and add a result.]</li>
  <li>[Achievement or duty with a number, for example: cut costs by 15%.]</li>
  <li>[Achievement or duty.]</li>
</ul>
<p><strong>[Previous Job Title]</strong> — [Company], [City, State]<br><em>[Month Year] – [Month Year]</em></p>
<ul>
  <li>[Achievement or duty.]</li>
  <li>[Achievement or duty.]</li>
</ul>
<h2>Education</h2>
<p><strong>[Degree]</strong> — [School], [City, State]<br><em>[Graduation Year]</em></p>
<h2>Skills</h2>
<p>[Skill one] · [Skill two] · [Skill three] · [Skill four]</p>`
  },
  {
    id: 'report',
    name: 'Report',
    desc: 'Summary, findings and recommendations',
    accent: '#0284c7',
    html: `<h1>Report Title</h1>
<p><em>Prepared by [Name] · [Date]</em></p>
<h2>Summary</h2>
<p>[One short paragraph with the main finding and the main recommendation.]</p>
<h2>Introduction</h2>
<p>[What this report covers and why it matters.]</p>
<h2>Findings</h2>
<ol>
  <li><strong>[Finding one.]</strong> [Details and data.]</li>
  <li><strong>[Finding two.]</strong> [Details and data.]</li>
  <li><strong>[Finding three.]</strong> [Details and data.]</li>
</ol>
<h2>Recommendations</h2>
<ul>
  <li>[Action to take, who does it, and when.]</li>
  <li>[Action to take, who does it, and when.]</li>
</ul>
<h2>Conclusion</h2>
<p>[Close the report and point to next steps.]</p>`
  },
  {
    id: 'essay',
    name: 'Essay',
    desc: 'Five-part essay with clear sections',
    accent: '#b45309',
    html: `<p>[Your Name]<br>[Professor Name]<br>[Course]<br>[Date]</p>
<h1 style="text-align: center">[Essay Title]</h1>
<p>[Introduction: state the topic, give background, and end with a clear thesis sentence.]</p>
<h2>[First Main Point]</h2>
<p>[Explain the point. Give evidence or an example. Say why it supports your thesis.]</p>
<h2>[Second Main Point]</h2>
<p>[Explain the point. Give evidence or an example. Say why it supports your thesis.]</p>
<h2>[Third Main Point]</h2>
<p>[Explain the point. Give evidence or an example. Say why it supports your thesis.]</p>
<h2>Conclusion</h2>
<p>[Restate the thesis in new words. Sum up the main points. End with a final thought.]</p>`
  },
  {
    id: 'meeting',
    name: 'Meeting notes',
    desc: 'Agenda, notes and action items',
    accent: '#059669',
    html: `<h1>Meeting Notes — [Topic]</h1>
<p><strong>Date:</strong> [Date] · <strong>Time:</strong> [Time]<br><strong>Attendees:</strong> [Names]<br><strong>Facilitator:</strong> [Name]</p>
<h2>Agenda</h2>
<ol>
  <li>[First topic]</li>
  <li>[Second topic]</li>
  <li>[Third topic]</li>
</ol>
<h2>Notes</h2>
<ul>
  <li>[Key point or decision.]</li>
  <li>[Key point or decision.]</li>
  <li>[Open question.]</li>
</ul>
<h2>Action Items</h2>
<table>
  <thead><tr><th>Task</th><th>Owner</th><th>Due</th></tr></thead>
  <tbody>
    <tr><td>[Task]</td><td>[Name]</td><td>[Date]</td></tr>
    <tr><td>[Task]</td><td>[Name]</td><td>[Date]</td></tr>
    <tr><td>[Task]</td><td>[Name]</td><td>[Date]</td></tr>
  </tbody>
</table>`
  },
  {
    id: 'plan',
    name: 'Project plan',
    desc: 'Goals, tasks, timeline and risks',
    accent: '#7c3aed',
    html: `<h1>Project Plan — [Project Name]</h1>
<p><strong>Owner:</strong> [Name] · <strong>Start:</strong> [Date] · <strong>Target date:</strong> [Date]</p>
<h2>Objective</h2>
<p>[What the project will do and how you will measure success.]</p>
<h2>Scope</h2>
<p><strong>In scope:</strong> [List the main work.]<br><strong>Out of scope:</strong> [List what the project will not do.]</p>
<h2>Tasks &amp; Timeline</h2>
<table>
  <thead><tr><th>Task</th><th>Owner</th><th>Start</th><th>Due</th><th>Status</th></tr></thead>
  <tbody>
    <tr><td>[Task]</td><td>[Name]</td><td>[Date]</td><td>[Date]</td><td>Not started</td></tr>
    <tr><td>[Task]</td><td>[Name]</td><td>[Date]</td><td>[Date]</td><td>Not started</td></tr>
    <tr><td>[Task]</td><td>[Name]</td><td>[Date]</td><td>[Date]</td><td>Not started</td></tr>
  </tbody>
</table>
<h2>Risks</h2>
<ul>
  <li>[Risk] — [How you will reduce it.]</li>
  <li>[Risk] — [How you will reduce it.]</li>
</ul>
<h2>Notes</h2>
<p>[Extra details, links, or decisions.]</p>`
  },
  {
    id: 'todo',
    name: 'To-do list',
    desc: 'Checklist for today and this week',
    accent: '#e11d48',
    html: `<h1>To-Do List</h1>
<p><em>[Date]</em></p>
<h2>Today</h2>
<ul style="list-style: none; padding-left: 0">
  <li>☐ [Task]</li>
  <li>☐ [Task]</li>
  <li>☐ [Task]</li>
</ul>
<h2>This Week</h2>
<ul style="list-style: none; padding-left: 0">
  <li>☐ [Task]</li>
  <li>☐ [Task]</li>
  <li>☐ [Task]</li>
</ul>
<h2>Later</h2>
<ul style="list-style: none; padding-left: 0">
  <li>☐ [Task]</li>
  <li>☐ [Task]</li>
</ul>`
  },
  {
    id: 'newsletter',
    name: 'Newsletter',
    desc: 'Short issue with stories and tips',
    accent: '#db2777',
    html: `<h1 style="text-align: center">[Newsletter Name]</h1>
<p style="text-align: center"><em>Issue [##] · [Month Year]</em></p>
<hr>
<h2>In This Issue</h2>
<ul>
  <li>[Story one]</li>
  <li>[Story two]</li>
  <li>[Story three]</li>
</ul>
<h2>[Feature Headline]</h2>
<p>[Opening paragraph that tells readers why this story matters.]</p>
<p>[Body text. Keep paragraphs short and add a subheading if the story is long.]</p>
<h2>[Second Story]</h2>
<p>[Two or three sentences about the second story.]</p>
<h2>Quick Tips</h2>
<ul>
  <li>[Tip one.]</li>
  <li>[Tip two.]</li>
</ul>
<p>[Sign-off and contact details.]</p>`
  },
  {
    id: 'invoice',
    name: 'Invoice',
    desc: 'Simple bill with item table',
    accent: '#475569',
    html: `<h1>Invoice</h1>
<p><strong>[Your Business Name]</strong><br>[Street Address]<br>[City, State ZIP]<br>[Email] · [Phone]</p>
<p><strong>Bill to:</strong><br>[Client Name]<br>[Client Company]<br>[Client Address]</p>
<p><strong>Invoice #:</strong> [0001]<br><strong>Issue date:</strong> [Date]<br><strong>Due date:</strong> [Date]</p>
<table>
  <thead><tr><th>Description</th><th>Qty</th><th>Rate</th><th>Amount</th></tr></thead>
  <tbody>
    <tr><td>[Item or service]</td><td>1</td><td>$0.00</td><td>$0.00</td></tr>
    <tr><td>[Item or service]</td><td>1</td><td>$0.00</td><td>$0.00</td></tr>
    <tr><td><strong>Total</strong></td><td></td><td></td><td><strong>$0.00</strong></td></tr>
  </tbody>
</table>
<p><strong>Payment terms:</strong> Due within 30 days. [Add payment details here.]</p>
<p>Thank you for your business.</p>`
  }
];
