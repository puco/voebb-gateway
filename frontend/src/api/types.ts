import type { components } from "./schema";

type S = components["schemas"];
export type Session = S["SessionOut"];
export type Card = S["CardOut"];
export type Reader = S["ReaderOut"];
export type Job = S["JobOut"];
export type JobState = Job["state"];
export type Loans = S["LoansOut"];
export type Loan = S["LoanOut"];
export type CardLoans = S["CardLoansOut"];
export type Visit = S["VisitOut"];
export type Site = S["SiteOut"];
export type WishAt = S["WishAtOut"];
export type Copy = S["CopyOut"];
export type Return = S["ReturnOut"];
export type Pickup = S["PickupOut"];
export type BagOut = S["BagOut"];
export type KeepOut = S["KeepOut"];
