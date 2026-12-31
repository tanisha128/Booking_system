/** Short names for the generated API types. Regenerate with `npm run api:types`. */
import type { components } from "./schema";

type Schemas = components["schemas"];

export type Me = Schemas["MeRead"];
export type Role = Schemas["Role"];
export type Tenant = Schemas["TenantRead"];
export type TenantUpdate = Schemas["TenantUpdate"];
export type Staff = Schemas["StaffRead"];
export type StaffUpdate = Schemas["StaffUpdate"];
export type Service = Schemas["ServiceRead"];
export type ServiceUpdate = Schemas["ServiceUpdate"];
export type Shift = Schemas["Shift"];
export type WeeklyHours = Schemas["WeeklyHoursRead"];
export type TimeOff = Schemas["TimeOffRead"];
export type Availability = Schemas["AvailabilityRead"];
export type Slot = Schemas["Slot"];
export type Booking = Schemas["BookingListItem"];
export type BookingCreate = Schemas["BookingCreate"];
export type BookingStatus = Schemas["BookingStatus"];
export type ChangeRequest = Schemas["ChangeRequestListItem"];
export type ChangeRequestCreate = Schemas["ChangeRequestCreate"];
export type ChangeRequestStatus = Schemas["ChangeRequestStatus"];
export type Call = Schemas["CallRead"];
export type CallListItem = Schemas["CallListItem"];
export type CallEvent = Schemas["CallEventRead"];
export type Handoff = Schemas["HandoffRead"];
export type HandoffStatus = Schemas["HandoffStatus"];
export type HandoffReason = Schemas["HandoffReason"];
export type Summary = Schemas["SummaryRead"];
export type Token = Schemas["TokenResponse"];
export type Message = Schemas["MessageRead"];
export type MessageKind = Schemas["MessageKind"];
export type MessageStatus = Schemas["MessageStatus"];
export type Sender = Schemas["SenderRead"];
