import { useEffect } from 'react';
import StaffdeckIcon, { type StaffdeckIconName } from '../components/StaffdeckIcon';

type TocGroup = {
  title: string;
  items: Array<{ id: string; label: string }>;
};

type Feature = {
  title: string;
  subtitle: string;
  body: string;
  icon: StaffdeckIconName;
  proof: string;
};

type QuickStep = {
  title: string;
  body: string;
  outcome: string;
};

type Scenario = {
  title: string;
  body: string;
  stack: string;
  tags: string[];
};

const TOC_GROUPS: TocGroup[] = [
  {
    title: 'Get Started',
    items: [
      { id: 'intro', label: 'Project Overview' },
      { id: 'install', label: 'Installation Guide' },
      { id: 'quickstart', label: 'Quick Start' },
    ],
  },
  {
    title: 'Core Capabilities',
    items: [
      { id: 'core-features', label: 'Capability Overview' },
      { id: 'runtime', label: 'Execution Loop' },
      { id: 'governance', label: 'Governance and Review' },
    ],
  },
  {
    title: 'Architecture Guide',
    items: [
      { id: 'architecture', label: 'Architecture Overview' },
      { id: 'flow', label: 'Execution Flow' },
    ],
  },
  {
    title: 'References and Examples',
    items: [
      { id: 'reference', label: 'Configuration Reference' },
      { id: 'development', label: 'Developer Guide' },
      { id: 'showcase', label: 'Examples' },
      { id: 'faq', label: 'FAQ' },
    ],
  },
];

const FEATURES: Feature[] = [
  {
    title: 'Digital Employee',
    subtitle: 'Role Boundaries',
    body: 'Each employee maintains its own role description, service scope, resource bindings, and operations history, separating support, commerce, operations, and knowledge roles.',
    icon: 'user',
    proof: 'Profile / Resources / Permissions',
  },
  {
    title: 'Knowledge Base',
    subtitle: 'Trusted Source',
    body: 'Parse policies, product, delivery, and service standards into searchable chunks, preserving citation trails in replies so answers remain verifiable.',
    icon: 'database',
    proof: 'Document / Bucket / snippet / Citation',
  },
  {
    title: 'Skills',
    subtitle: 'Reusable Capabilities',
    body: 'Package browser, query, document-processing, MCP, and project workflows as skills that multiple employees can reuse and improve.',
    icon: 'spark',
    proof: 'Run Test / Version / Publish',
  },
  {
    title: 'SOP',
    subtitle: 'Flow Constraints',
    body: 'Describe flows with nodes, required information, allowed actions, interruption policy, and response rules. Do not ask again for information already provided.',
    icon: 'filter',
    proof: 'Node / Slot / Action Allowlist',
  },
  {
    title: 'Tools',
    subtitle: 'Business Actions',
    body: 'Use HTTP and built-in tools to connect orders, products, knowledge retrieval, or internal services so employees can query, validate, create, and trigger actions.',
    icon: 'tool',
    proof: 'Schema / Test / Call Logs',
  },
  {
    title: 'Memory',
    subtitle: 'Long-term Context',
    body: 'Retain user preferences, project context, review conclusions, and collaboration habits as searchable records so future conversations can inherit verified context.',
    icon: 'history',
    proof: 'Extract / Recall / Reuse',
  },
  {
    title: 'Scheduled Tasks',
    subtitle: 'Always On',
    body: 'Run employee prompts once, daily, weekly, or monthly for inspections, reports, reminders, exception follow-up, and recurring analysis.',
    icon: 'clock',
    proof: 'Plan / Execute / History',
  },
  {
    title: 'Tracking and Feedback',
    subtitle: 'Operations Loop',
    body: 'Connect routing, tool calls, replies, and improvement evidence with conversation logs, Trace, feedback analysis, and events so failures can be located precisely.',
    icon: 'eye',
    proof: 'Trace / Feedback / Event',
  },
];

const QUICK_STEPS: QuickStep[] = [
  {
    title: 'Start StaffDeck and connect a model',
    body: 'Start the local service, open Models and test the connection to your provider.',
    outcome: 'The console, chat and API documentation are available on the same port.',
  },
  {
    title: 'Choose a role',
    body: 'Start with a familiar task, such as looking up a return policy or answering questions about internal procedures.',
    outcome: 'The employee knows which requests it can handle and which ones to hand off.',
  },
  {
    title: 'Add knowledge and an SOP',
    body: 'Upload the relevant documents to a knowledge base. For each step in the SOP, specify what information to collect, which actions to allow and how to respond.',
    outcome: 'Employees follow business rules instead of improvising.',
  },
  {
    title: 'Connect the necessary tools',
    body: 'Connect only the tools an employee truly needs, such as order lookup, product purchase, internal queries, or knowledge retrieval.',
    outcome: 'Tool calls are verifiable, and their parameters and results can be reviewed.',
  },
  {
    title: 'Test realistic requests',
    body: 'Try a complete request, then leave out a required detail. Correct an earlier answer, interrupt a task and ask for a human handoff.',
    outcome: 'The flow skips information already provided and asks for confirmation before critical actions.',
  },
  {
    title: 'Review and improve',
    body: 'Use execution traces and feedback to find where tasks go wrong. Update the instructions and repeat the same test.',
    outcome: 'You can compare results before and after each change.',
  },
];

const SCENARIOS: Scenario[] = [
  {
    title: 'After-sales Support Assistant',
    body: 'Refund, return, and exchange flows require order confirmation, eligibility checks, reason collection, and controlled commitments, making them ideal for validating SOPs and tool calls.',
    stack: 'After-sales SOP -> Order Lookup Tool -> risk response rules -> Trace Review',
    tags: ['Order Confirmation', 'Eligibility Lookup', 'Hand Off to a Human'],
  },
  {
    title: 'Commerce Assistant',
    body: 'Combine product knowledge, price-comparison skills, and purchase tools for recommendations, price explanations, order confirmation, and result feedback.',
    stack: 'Product Knowledge Base -> Price Comparison Skill -> Purchase SOP -> Tool Result Feedback',
    tags: ['Product Knowledge', 'Price Comparison', 'Order Confirmation'],
  },
  {
    title: 'Operations Assistant',
    body: 'Configure inspections, weekly reports, exception reminders, and follow-ups as scheduled tasks so employees can keep working in the background.',
    stack: 'Scheduled Task -> Run Record -> Memory Retention -> Reuse in the Next Run',
    tags: ['Cron', 'Weekly Report', 'Ongoing Tracking'],
  },
  {
    title: 'Internal Knowledge Assistant',
    body: 'Capture policies, delivery documents, and service standards in a knowledge base, then refine them continuously with citations and feedback.',
    stack: 'Knowledge Base -> Citation Response -> Feedback Analysis -> Knowledge Update',
    tags: ['Policy Q&A', 'Citation Sources', 'Standards Governance'],
  },
];

const ARCHITECTURE_LAYERS = [
  ['Entry Layer', 'Chat handles real user requests; the enterprise console handles configuration, operations, and review.'],
  ['Configuration Layer', 'Models, employees, knowledge bases, skills, SOPs, tools, and scheduled tasks define employee capabilities together.'],
  ['Runtime Layer', 'The router, agent loop, skill runtime and response generator work together to complete each task.'],
  ['Context Layer', 'Knowledge citations, long-term memory, conversation state, and feedback feed the next decision.'],
  ['Observability Layer', 'Trace, event logs, and feedback analysis make every execution traceable and improvable.'],
];

export default function TutorialPage() {
  useEffect(() => {
    const rawHash = window.location.hash.slice(1);
    if (!rawHash) return undefined;
    let targetId = rawHash;
    try {
      targetId = decodeURIComponent(rawHash);
    } catch {
      targetId = rawHash;
    }

    const frame = window.requestAnimationFrame(() => {
      const target = document.getElementById(targetId);
      if (!target) return;
      const top = target.getBoundingClientRect().top + window.scrollY - 24;
      const previousScrollBehavior = document.documentElement.style.scrollBehavior;
      document.documentElement.style.scrollBehavior = 'auto';
      window.scrollTo(0, Math.max(top, 0));
      document.documentElement.style.scrollBehavior = previousScrollBehavior;
    });

    return () => window.cancelAnimationFrame(frame);
  }, []);

  return (
    <main className="tutorial-doc-page">
      <section className="tutorial-doc-hero" id="intro">
        <div className="tutorial-doc-hero-copy">
          <span className="ui-typography tutorial-doc-eyebrow">StaffDeck Docs</span>
          <h1 className="ui-typography">Set up and manage digital employees</h1>
          <p className="ui-typography">
            Connect a model, assign knowledge and tools, and define the steps an employee follows. Use conversation history and execution traces to review the results.
          </p>
          <div className="tutorial-doc-actions">
            <a className="tutorial-doc-primary-action" href="#quickstart">Quick Start</a>
            <a className="tutorial-doc-secondary-action" href="#core-features">View Core Capabilities</a>
          </div>
          <div className="tutorial-doc-proof-row">
            <span><strong>8</strong>Core Modules</span>
            <span><strong>6</strong>Execution Steps</span>
            <span><strong>4</strong>Recommended Scenarios</span>
          </div>
        </div>
        <div className="tutorial-doc-hero-map" aria-label="StaffDeck runtime map">
          <span className="tutorial-doc-map-label">Agent-native business runtime</span>
          <div className="tutorial-doc-map-grid">
            {FEATURES.slice(0, 6).map((feature) => (
              <span key={feature.title}>
                <StaffdeckIcon name={feature.icon} />
                <em>{feature.title}</em>
              </span>
            ))}
          </div>
          <div className="tutorial-doc-map-line">
            <strong>Conversation</strong>
            <i />
            <strong>Workflow</strong>
            <i />
            <strong>Operations</strong>
          </div>
        </div>
      </section>

      <div className="tutorial-doc-shell">
        <aside className="tutorial-doc-nav" aria-label="StaffDeck guide contents">
          <div className="tutorial-doc-nav-title">
            <span>Directory</span>
            <strong>Page Section</strong>
          </div>
          {TOC_GROUPS.map((group) => (
            <nav key={group.title}>
              <span>{group.title}</span>
              {group.items.map((item) => (
                <a key={item.id} href={`#${item.id}`}>{item.label}</a>
              ))}
            </nav>
          ))}
        </aside>

        <div className="tutorial-doc-main">

      <section className="tutorial-doc-section tutorial-doc-intro-panel">
        <div>
          <span className="ui-typography tutorial-doc-eyebrow">Project Overview</span>
          <h2 className="ui-typography">Give each employee a clear role and a workflow.</h2>
          <p className="ui-typography">
            Each employee has its own knowledge, SOPs, tools and memory. You can review the steps behind a reply, see which sources the employee used and identify where a task needs human attention.
          </p>
        </div>
        <div className="tutorial-doc-pain-grid">
          <span>Track workflow progress</span>
          <span>Keep knowledge current</span>
          <span>Control tool access</span>
          <span>Review failed tasks</span>
        </div>
      </section>

      <section className="tutorial-doc-section" id="install">
        <SectionHeading
          eyebrow="Getting Started"
          title="Installation and Access"
          body="Recommended single-port startup: the console, chat, and API docs are mounted by one FastAPI process for local demos and external tunnel testing."
        />
        <div className="tutorial-doc-install-grid">
          <div className="tutorial-doc-command-card">
            <span>One-click Start</span>
            <code>scripts/dev_up.sh</code>
            <p>Build the frontend and mount Chat, the enterprise console, and the API.</p>
          </div>
          <div className="tutorial-doc-command-card">
            <span>Run in Background</span>
            <code>DETACH=1 scripts/dev_up.sh</code>
            <p>Suitable for browser validation and long-running demos.</p>
          </div>
          <div className="tutorial-doc-command-card">
            <span>View Status</span>
            <code>scripts/dev_status.sh</code>
            <p>Confirm the port, health check, and log location.</p>
          </div>
          <div className="tutorial-doc-command-card">
            <span>Stop Service</span>
            <code>scripts/dev_down.sh</code>
            <p>Stop the local process managed by the script.</p>
          </div>
        </div>
      </section>

      <section className="tutorial-doc-section" id="quickstart">
        <SectionHeading
          eyebrow="Quick Start"
          title="Configure your first employee"
          body="Start with one common request. Test the response, review the execution trace and save the configuration that worked."
        />
        <div className="tutorial-doc-steps">
          {QUICK_STEPS.map((step, index) => (
            <article key={step.title} className="tutorial-doc-step">
              <em>{String(index + 1).padStart(2, '0')}</em>
              <div>
                <h3 className="ui-typography">{step.title}</h3>
                <p className="ui-typography">{step.body}</p>
              </div>
              <strong>{step.outcome}</strong>
            </article>
          ))}
        </div>
      </section>

      <section className="tutorial-doc-section" id="core-features">
        <SectionHeading
          eyebrow="Core Features"
          title="What a digital employee can do"
          body="Define the employee’s responsibilities, choose which sources it can consult and decide which actions require confirmation."
        />
        <div className="tutorial-doc-feature-grid">
          {FEATURES.map((feature) => (
            <article key={feature.title} className="tutorial-doc-feature">
              <span><StaffdeckIcon name={feature.icon} /></span>
              <em>{feature.subtitle}</em>
              <strong>{feature.title}</strong>
              <p>{feature.body}</p>
              <small>{feature.proof}</small>
            </article>
          ))}
        </div>
      </section>

      <section className="tutorial-doc-section tutorial-doc-runtime" id="runtime">
        <SectionHeading
          eyebrow="Runtime Loop"
          title="How a business request moves forward"
          body="Follow a request from the first message through the final reply. The execution trace records the decisions along the way."
        />
        <div className="tutorial-doc-loop">
          {['Receive a message', 'Identify intent', 'Run an SOP or skill', 'Search knowledge and call tools', 'Generate a reply', 'Record results and feedback'].map((item) => (
            <span key={item}>{item}</span>
          ))}
        </div>
      </section>

      <section className="tutorial-doc-section" id="governance">
        <SectionHeading
          eyebrow="Operations"
          title="Monitor and improve digital employees"
          body="Production enterprise AI must show what it did, why it did it, where it failed, and how to improve next time."
        />
        <div className="tutorial-doc-governance-grid">
          {['Conversation logs record the input and output of every turn.', 'The execution trace shows routing decisions, collected fields and tool calls.', 'Analyze feedback to find out why tasks failed.', 'Memory keeps preferences and review findings for future conversations.', 'Schedule recurring work to run automatically.', 'Copy and reuse capabilities from the marketplace.'].map((item) => (
            <span key={item}><StaffdeckIcon name="check" />{item}</span>
          ))}
        </div>
      </section>

      <section className="tutorial-doc-section" id="architecture">
        <SectionHeading
          eyebrow="Architecture"
          title="Architecture Overview"
          body="This repository contains the backend service, enterprise console, and chat experience. The console configures, chat consumes, and the backend runs conversations, knowledge, tools, and tasks."
        />
        <div className="tutorial-doc-architecture">
          {ARCHITECTURE_LAYERS.map(([title, body]) => (
            <article key={title}>
              <strong>{title}</strong>
              <p>{body}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="tutorial-doc-section" id="flow">
        <SectionHeading
          eyebrow="Execution Flow"
          title="Core Execution Flow"
          body="Every step from user message to final reply should have evidence in logs and Trace."
        />
        <pre className="tutorial-doc-code">{`User message
  -> Chat API
  -> Router
  -> Skill / SOP / Knowledge / Tool
  -> Agent Loop
  -> Response Generator
  -> Trace / Feedback / Memory`}</pre>
      </section>

      <section className="tutorial-doc-section" id="reference">
        <SectionHeading
          eyebrow="Reference"
          title="Configure Reference"
          body="These are configuration checks and acceptance criteria, not navigation shortcuts."
        />
        <div className="tutorial-doc-reference-grid">
          <span>Model: one default model, successful connection test, and masked credentials.</span>
          <span>Employee: clear role boundaries, explicit resource bindings, and manageable status.</span>
          <span>Knowledge: documents are parsed, citations can be retrieved, and standards can be reviewed.</span>
          <span>SOP: define each step, required fields, allowed actions and response rules.</span>
          <span>Tool: validate the parameters and check the result of a test call.</span>
          <span>Operations: logs, Trace, feedback, and memory form a closed loop.</span>
        </div>
      </section>

      <section className="tutorial-doc-section" id="development">
        <SectionHeading
          eyebrow="Development"
          title="Developer Guide"
          body="Keep one principle during development: configuration changes must be runtime-verifiable, and failures must be explainable through Trace."
        />
        <div className="tutorial-doc-dev-grid">
          <div><code>scripts/dev_status.sh</code><span>View Current Service Status</span></div>
          <div><code>scripts/dev_down.sh</code><span>Stop the Single-port Service</span></div>
          <div><code>cd backend && .venv/bin/pytest</code><span>Run Backend Tests</span></div>
          <div><code>cd frontend-enterprise && npm run build</code><span>Validate the Enterprise Console Build</span></div>
        </div>
      </section>

      <section className="tutorial-doc-section" id="showcase">
        <SectionHeading
          eyebrow="Showcase"
          title="Enterprise scenarios to pilot first"
          body="Start with low-risk, process-heavy, reviewable tasks, then gradually connect stronger tools and higher-risk actions."
        />
        <div className="tutorial-doc-showcase-grid">
          {SCENARIOS.map((scenario) => (
            <article key={scenario.title}>
              <h3 className="ui-typography">{scenario.title}</h3>
              <p className="ui-typography">{scenario.body}</p>
              <code>{scenario.stack}</code>
              <div>
                {scenario.tags.map((tag) => <span key={tag} className="ui-tag">{tag}</span>)}
              </div>
            </article>
          ))}
        </div>
      </section>

      <section className="tutorial-doc-section" id="faq">
        <SectionHeading
          eyebrow="FAQ"
          title="Troubleshooting"
          body="Most issues can be diagnosed across six layers: model, knowledge, SOP, tools, permissions, and Trace."
        />
        <div className="tutorial-doc-faq">
          <details open>
            <summary>Why did the model connection test fail?</summary>
            <p>Check the API key, model ID, account balance and network connection. Confirm whether your provider requires <code>/v1</code> in the base URL. Test the default model again before opening chat.</p>
          </details>
          <details>
            <summary>Why does the SOP repeat follow-up questions?</summary>
            <p>Check the node instructions, <code>expected_user_info</code> and the fields extracted from earlier replies. Ask only for information that is still missing.</p>
          </details>
          <details>
            <summary>What if a tool is not called?</summary>
            <p>Check that the tool is enabled, assigned to this employee and included in the node’s <code>allowed_actions</code>. Verify that the arguments match the tool schema.</p>
          </details>
          <details>
            <summary>Why are citations missing from my knowledge base?</summary>
            <p>Check document parsing, whether the knowledge base is bound to the current employee, and whether the question covers key document concepts.</p>
          </details>
        </div>
      </section>
        </div>
      </div>
    </main>
  );
}

function SectionHeading({ eyebrow, title, body }: { eyebrow: string; title: string; body: string }) {
  return (
    <div className="tutorial-doc-section-heading">
      <span className="ui-typography tutorial-doc-eyebrow">{eyebrow}</span>
      <h2 className="ui-typography">{title}</h2>
      <p className="ui-typography">{body}</p>
    </div>
  );
}
