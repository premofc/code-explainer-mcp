# Beginner pilot task cards

Give learners only the task card for the current session. Keep the answer key below the facilitator heading out of learner view. Use the same time limit and question wording in both conditions.

## Task A: total even values

```python
def total_even(numbers):
    total = 0
    for number in numbers:
        if number % 2 == 0:
            total += number
    return total
```

Ask the learner:

1. In everyday words, what is this function for?
2. What does it give back for `[2, 3, 4]`? Show how `total` changes.
3. What would happen for an empty list?
4. Change it so negative even numbers are ignored. Explain the change and try it with `[-4, 2, 3, 4]`.
5. What does a passing example tell us? What does it not prove?

## Task B: clean and label names

```python
def label_names(names):
    labels = []
    for name in names:
        cleaned = name.strip()
        labels.append(cleaned.title())
    return ", ".join(labels)
```

Ask the learner:

1. In everyday words, what is this function for?
2. What does it give back for `[" ada ", "GRACE"]`? Show how `labels` changes.
3. What would happen for an empty list?
4. Change it so blank names are ignored. Explain the change and try it with `[" ada ", "   ", "GRACE"]`.
5. What does a passing example tell us? What does it not prove?

## Facilitator answer key

### Task A

- It adds the even numbers in the input list and returns their sum.
- For `[2, 3, 4]`, `total` starts at 0, becomes 2, stays 2 for 3, then becomes 6; the result is 6.
- Empty input returns 0 because the loop runs zero times and `total` remains 0.
- One valid change is to add `if number < 0: continue` before the even check. `[-4, 2, 3, 4]` then returns 6.
- A passing example checks that example and input; it does not prove every case works.

### Task B

- It removes outer whitespace from each name, title-cases it, then joins the names with comma and space.
- The intermediate list becomes `["Ada", "Grace"]`; the result is `"Ada, Grace"`.
- Empty input returns the empty string because the joined list has no items.
- One valid change is to skip the item when `cleaned` is empty before appending. The example returns `"Ada, Grace"`.
- A passing example checks that example and input; it does not prove every case works.

Score understanding with the 0–2 rubric in [LEARNER_PILOT.md](LEARNER_PILOT.md), including whether the learner can make and explain the related change without help.
