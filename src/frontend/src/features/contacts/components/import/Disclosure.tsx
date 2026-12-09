import { useId, useState, type ReactNode } from "react";
import { Button } from "@gouvfr-lasuite/ui-components";
import { ChevronDown, ChevronRight } from "@gouvfr-lasuite/ui-components/icons";

interface DisclosureProps {
  title: string;
  children: ReactNode;
}

/** A button that shows or hides the content below it. The content starts hidden. */
export const Disclosure = ({ title, children }: DisclosureProps) => {
  const [open, setOpen] = useState(false);
  const contentId = useId();

  return (
    <div className="import-modal__disclosure">
      <Button
        color="neutral"
        variant="tertiary"
        size="small"
        icon={open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
        aria-expanded={open}
        aria-controls={contentId}
        onClick={() => setOpen(!open)}
      >
        {title}
      </Button>
      <div id={contentId} hidden={!open}>
        {children}
      </div>
    </div>
  );
};
