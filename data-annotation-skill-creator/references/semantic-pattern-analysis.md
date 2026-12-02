# Training semantic analysis

The Rule Inducer explores Training through Query v3 to discover reusable annotation distinctions.

It may use counts, lexical inspection, contrasts, regex experiments, grouping or small scripts as analysis aids. Query v3 supports batch payloads, server-side field projection, bounded rows/groups, regex comparison, compact crosstabs and bounded context windows when the Task Contract declares the corresponding operations. These tools reduce data movement; they do not prescribe the Inducer's reasoning strategy.

The Inducer proposes structured Candidates. Only a fresh Candidate-specific Auditor plus fixed reduction can admit a rule into the Formal Audit.
