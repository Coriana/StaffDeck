import { useEffect, useState, type ReactNode } from "react";
import {
  Brain,
  ChevronLeft,
  ChevronRight,
  IdCard,
  Workflow,
  XIcon,
} from "lucide-react";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import galleryImage from "@/assets/onboarding-gallery.png";
import profileImage from "@/assets/onboarding-profile.png";

export const ONBOARDING_SEEN_KEY = "staffdeck_onboarding_guide_seen";

/** Custom event that lets any part of the app re-open the onboarding guide. */
export const OPEN_ONBOARDING_EVENT = "staffdeck-open-onboarding";
export const OPEN_QUICK_START_EVENT = "staffdeck-open-quick-start";

type GuideCard = {
  icon: ReactNode;
  title: string;
  description: string;
};

type GuideStep = {
  image: string;
  eyebrow: string;
  titleLines: string[];
  description: string;
  cards: GuideCard[];
};

const CARD_ICON_CLASS = "size-[18px] text-white";
const CARD_BADGE_CLASS = "font-sans text-[16px] font-bold text-white";

const STEPS: GuideStep[] = [
  {
    image: galleryImage,
    eyebrow: "Welcome to StaffDeck",
    titleLines: ["Build and manage", "your digital workforce"],
    description:
      "Give digital employees a role, show them how to work, and let them handle repetitive tasks.",
    cards: [
      {
        icon: <IdCard className={CARD_ICON_CLASS} />,
        title: "Manage AI like employees",
        description: "Set a role and track each employee’s progress.",
      },
      {
        icon: <Workflow className={CARD_ICON_CLASS} />,
        title: "Follow a workflow",
        description: "Define the steps, tools, and approvals for each task.",
      },
      {
        icon: <Brain className={CARD_ICON_CLASS} />,
        title: "Use your business knowledge",
        description: "Add documents so answers can cite their sources.",
      },
    ],
  },
  {
    image: profileImage,
    eyebrow: "Getting started",
    titleLines: ["Set up an employee", "in three steps"],
    description: "Choose a model, add capabilities, and try a task in chat.",
    cards: [
      {
        icon: <span className={CARD_BADGE_CLASS}>01</span>,
        title: "Connect a model",
        description: "Choose an OpenAI-compatible model.",
      },
      {
        icon: <span className={CARD_BADGE_CLASS}>02</span>,
        title: "Add capabilities",
        description: "Assign knowledge bases, skills, SOPs, and tools.",
      },
      {
        icon: <span className={CARD_BADGE_CLASS}>03</span>,
        title: "Start a conversation",
        description: "Ask your employee to complete a task in chat.",
      },
    ],
  },
];

export default function OnboardingGuide() {
  const [open, setOpen] = useState(false);
  const [step, setStep] = useState(0);

  useEffect(() => {
    const seen = window.localStorage.getItem(ONBOARDING_SEEN_KEY);
    if (!seen) {
      setStep(0);
      setOpen(true);
    }
  }, []);

  useEffect(() => {
    const reopen = () => {
      setStep(0);
      setOpen(true);
    };
    window.addEventListener(OPEN_ONBOARDING_EVENT, reopen);
    return () => window.removeEventListener(OPEN_ONBOARDING_EVENT, reopen);
  }, []);

  function finish() {
    window.localStorage.setItem(ONBOARDING_SEEN_KEY, "1");
    setOpen(false);
    window.dispatchEvent(new Event(OPEN_QUICK_START_EVENT));
  }

  function goPrev() {
    setStep((prev) => Math.max(0, prev - 1));
  }

  function goNext() {
    if (step >= STEPS.length - 1) {
      finish();
    } else {
      setStep((prev) => Math.min(STEPS.length - 1, prev + 1));
    }
  }

  function handleOpenChange(next: boolean) {
    if (!next) finish();
    else setOpen(true);
  }

  const current = STEPS[step];
  const isFirst = step === 0;
  const isLast = step === STEPS.length - 1;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        showCloseButton={false}
        className="grid w-[430px] max-w-[calc(100vw-2rem)] max-h-[calc(100dvh-2rem)] grid-cols-1 gap-0 overflow-y-auto rounded-[20px] border-0 p-0 ring-0 sm:max-w-[calc(100vw-2rem)] lg:w-[904px] lg:grid-cols-[474px_430px]"
      >
        <DialogTitle className="sr-only">
          {current.titleLines.join(" ")}
        </DialogTitle>

        <div className="hidden min-h-[560px] bg-[#e9eef6] lg:block">
          <img
            key={current.image}
            src={current.image}
            alt=""
            className="size-full object-cover object-top-left"
          />
        </div>

        <div className="relative flex min-h-[560px] flex-col justify-between gap-4 bg-linear-to-b from-[#f9fcff] to-[#e3f1ff] px-5 pt-[10px] pb-[32px] sm:px-[36px]">
          <div className="flex items-center justify-end">
            <button
              type="button"
              onClick={finish}
              aria-label="Close guide"
              className="flex size-[20px] items-center justify-center text-[#757f9c] transition-colors hover:text-[#18181a]"
            >
              <XIcon className="size-[14px]" />
            </button>
          </div>

          <div className="flex flex-col gap-[24px]">
            <div className="flex flex-col gap-[4px]">
              <span className="-skew-x-6 text-[12px] leading-none text-[#464c5e]">
                {current.eyebrow}
              </span>
              <div className="-skew-x-6">
                {current.titleLines.map((line) => (
                  <p
                    key={line}
                    className="bg-linear-to-r from-[#105acf] to-[#007bff] bg-clip-text text-[26px] leading-tight font-semibold text-transparent sm:text-[32px] sm:leading-[44px]"
                  >
                    {line}
                  </p>
                ))}
              </div>
              <p className="text-[12px] leading-[20px] text-[#757f9c]">
                {current.description}
              </p>
            </div>

            <div className="flex flex-col gap-[12px]">
              {current.cards.map((card) => (
                <div
                  key={card.title}
                  className="flex items-center gap-[8px] rounded-[14px] bg-white/60 px-[12px] py-[10px]"
                >
                  <div className="flex size-[32px] shrink-0 items-center justify-center rounded-[8px] bg-linear-to-br from-[#89b6ff] to-[#527aff]">
                    {card.icon}
                  </div>
                  <div className="flex min-w-0 flex-col gap-[4px]">
                    <p className="text-[14px] leading-tight text-[#464c5e]">
                      {card.title}
                    </p>
                    <p className="text-[12px] leading-snug text-[#59637f]">
                      {card.description}
                    </p>
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-[4px] text-[#757f9c]">
              <button
                type="button"
                onClick={goPrev}
                disabled={isFirst}
                aria-label="Previous"
                className="flex size-[14px] items-center justify-center transition-colors enabled:hover:text-[#18181a] disabled:cursor-default disabled:opacity-40"
              >
                <ChevronLeft className="size-[14px]" />
              </button>
              <span className="text-[12px]">
                {step + 1}/{STEPS.length}
              </span>
              <button
                type="button"
                onClick={goNext}
                disabled={isLast}
                aria-label="Next"
                className="flex size-[14px] items-center justify-center transition-colors enabled:hover:text-[#18181a] disabled:cursor-default disabled:opacity-40"
              >
                <ChevronRight className="size-[14px]" />
              </button>
            </div>

            <div className="flex items-center gap-[12px]">
              <button
                type="button"
                onClick={finish}
                className="flex items-center justify-center rounded-[10px] border-[0.5px] border-[#e3e7f1] bg-white px-4 py-2 text-[14px] text-[#59637f] transition-colors hover:bg-[#f6f6f6] hover:text-[#18181a] sm:w-[80px]"
              >
                Skip
              </button>
              <button
                type="button"
                onClick={goNext}
                className="flex items-center justify-center rounded-[10px] bg-[#18181a] px-4 py-2 text-[14px] whitespace-nowrap text-white transition-colors hover:bg-[#303030] sm:w-[134px]"
              >
                {isLast ? "Get started" : "Next"}
              </button>
            </div>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
