import { createFileRoute } from "@tanstack/react-router";
import { OtherContactsPage } from "@/features/contacts/pages/OtherContactsPage";

export const Route = createFileRoute("/_app/other-contacts/")({
  component: OtherContactsPage,
});
