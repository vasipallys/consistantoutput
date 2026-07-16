Test Requirement: E-Commerce Discount & Tax Calculator
1. Objective
Create a function/module that calculates the final order total for a shopping cart, applying a promotional discount code and local sales tax based on the user's location.

2. Input Data Structure
The generator should expect an input object containing:

items: An array of objects, where each object has id (string), price (positive float), and quantity (positive integer).

discountCode: A string (optional, can be null or empty).

stateCode: A 2-letter US state code (string, e.g., "NY", "CA", "TX").

3. Business Logic & Rules
Subtotal Calculation: Calculate the initial total of all items (price * quantity).

Discount Application:

If discountCode is "SAVE10", apply a 10% discount to the subtotal.

If discountCode is "FLAT20", subtract $20 from the subtotal.

Discounts cannot make the subtotal negative. If a flat discount exceeds the subtotal, the subtotal becomes $0.00.

If the code is invalid or missing, apply a 0% discount.

Tax Application: Calculate tax after the discount has been applied. Tax rates vary by stateCode:

CA: 8.25%

NY: 8.00%

TX: 6.25%

All other states: 5.00%

Rounding: The final subtotal, tax amount, and total must be rounded to exactly two decimal places.

4. Edge Cases & Validation to Handle
Throw an error if items is empty.

Throw an error if any item price or quantity is less than or equal to zero.

Ensure the code handles case-insensitivity for the discount code (e.g., "save10" should work just like "SAVE10").

5. Expected Output Structure
The function should return an object with the following fields:

JSON
{
  "subtotal": 100.00,
  "discountApplied": 10.00,
  "taxAmount": 7.43,
  "grandTotal": 97.43
}