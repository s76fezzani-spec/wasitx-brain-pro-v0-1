# WASITx Data Model Foundation v0.1

## Core entities
- Party
- Client
- Supplier
- Product
- Request
- Opportunity
- Offer
- Deal
- Agreement
- Commission
- Communication
- Document
- Source
- VerificationRecord
- Evaluation
- Incident
- Outcome
- Lesson

## Relationships
Party may be a Client or Supplier.
Request creates or updates an Opportunity.
Opportunity may involve one Client, one or more Suppliers, Products, Offers, Communications, Documents, Evaluations, Agreements and Outcomes.
Agreement governs disclosure, commission and non-circumvention.
Outcome creates Lessons and updates party/product/deal-type history.

## Design principle
Do not overwrite important historical information. Store the current active value together with historical/superseded assertions.
