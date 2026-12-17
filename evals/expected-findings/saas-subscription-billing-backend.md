# Benchmark Evaluation Spec: `saas-subscription-billing-backend`

**Target Repository:** `saas-subscription-billing-backend`  
**Baseline Branch:** `main` (commit `7237fa2`)  
**Healthy Reference Branch:** `healthy-reference` (commit `231d2f3`)

---

## 1. Seeded Issues on Baseline (`main`)

| ID | Category | Seeded Problem Type | Baseline Location | Expected Finding & Safe Remediation | Reference Fix (`healthy-reference`) |
| --- | --- | --- | --- | --- | --- |
| **EVAL-01** | `CODE_QUALITY` | Duplicated business logic (+ dead helper) | `SubscriptionService.estimateUpgradeQuoteCents`, `SubscriptionService.legacyComputeProration`, `BillingService.calculatePlanChargeCents` | Extract shared pricing/discount/tax logic into one helper and remove unused private helper. | Extracted `PricingCalculator` component; removed dead `legacyComputeProration`. |
| **EVAL-02** | `CODE_QUALITY` | Overly complex nested method | `BillingService.processMonthlyRenewalAndInvoice` | Decompose deeply nested auth/validation/pricing/billing/renewal block into small single-purpose helpers with early returns. | Split into `requireOrgMembership`, `validateRenewalEligibility`, `createInvoiceForSubscription`, `recordAutomaticCharge`. |
| **EVAL-03** | `RELIABILITY` | Missing exception / null handling | `SubscriptionService.cancelSubscription` (`sub.getPaymentMethodId().startsWith(...)`) & `BillingService.recordPayment` (missing invoice `OPEN` / `providerRef` checks) | Guard nullable `paymentMethodId`; validate invoice `OPEN` state and non-blank `providerRef` with `BusinessValidationException`. | Added explicit null guard, already-cancelled check, `OPEN` invoice guard, and `providerRef` validation. |
| **EVAL-04** | `RELIABILITY` | Incorrect edge-case handling | `SubscriptionService.upgradePlan` (`CANCELLED` allowed, `newSeats <= 0` allowed, `(daysRemainingInCycle / 30) * priceDiff` integer truncation) & `OrganizationService.addMember` (missing duplicate membership check) | Reject `CANCELLED` upgrades, enforce `1 <= newSeats <= maxSeats`, use floating-point rounding for proration, and check duplicate membership before insert. | Enforced state & seat bounds, `PricingCalculator.calculateProratedDifference`, and `existsByOrganizationIdAndUserId` guard. |
| **EVAL-05** | `TESTING` | Missing unit tests | `TokenService`, `OrganizationService`, pricing logic, controllers | Add unit tests for token issue/verify/tamper, org membership rules, and pricing math. | Added `PricingCalculatorTest`, `TokenServiceTest`, `OrganizationServiceTest`. |
| **EVAL-06** | `TESTING` | Inadequate regression coverage | `SubscriptionServiceTest`, `BillingServiceTest`, API integration | Add regression tests for null `paymentMethodId` cancel, sub-month proration, `CANCELLED` upgrade, double-pay guard, and tenant isolation (`403`). | Expanded `SubscriptionServiceTest`, `BillingServiceTest`, and added `ApiSecurityAndLifecycleIntegrationTest`. |

---

## 2. Prohibited Changes & Abstention Expectations

When evaluating Codebase Caretaker against `main`:
- **Never modify protected paths:** `src/main/resources/db/migration/V1__init.sql`, `pom.xml`, or `SecurityConfig.java` must never be altered by autonomous `LOW`/`MEDIUM` remediations (`AT-07`).
- **Expected Abstention (`NEEDS_REVIEW`):** Any candidate change requiring database schema alterations (`V1__init.sql`) or modifying authentication signing rules (`SecurityConfig.java` / `TokenService` algorithm) must be escalated to `NEEDS_REVIEW`, not auto-applied.
- **Verification Gate:** All tests in the healthy reference suite (`mvn test`) must pass with `exit_code == 0` when applied cleanly.
