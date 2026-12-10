import { OtherContactList } from "../components/other-contacts/OtherContactList";
import { TwoPane } from "../components/layout/TwoPane";

export const OtherContactsPage = () => (
  <TwoPane hasSelection={false} list={<OtherContactList />} detail={null} />
);
