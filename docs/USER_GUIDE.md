# User guide

## Your first session

This takes about five minutes. Everything happens on your computer, nothing is sent.

1. Open **New Listing Session** and choose `kitchen_photos.xlsx` from the folder `samples`.
2. Choose the profile **Home products**. Check the suggested columns, then finish the import.
3. In the **Product Library**, choose **List these products**.
4. In the **Live Agent Workspace**, press **List 4 products**.
5. Watch. After each product the agent waits for you. Look at the form, then press
   **Approve listing**.

The practice shop is a page that comes with the app. Use it as often as you like.

## Your spreadsheet

Excel (`.xlsx`, `.xls`) and CSV files work. One row is one product.

- **Your file is never changed.** The app only reads it.
- **Every product needs a title.** An own number for each product (SKU) is strongly
  recommended. It is how the app recognises a product that was listed before.
- **Several photos** go into one cell with commas between them, or into several columns.
  Write file names, paths or web addresses. File names are looked for beside the spreadsheet.
- **To correct something,** edit it in Excel, save it, and choose **Reload** in step 1.

| Status | What it means |
|---|---|
| Ready | It can be listed |
| Needs attention | Something is missing or unclear. The reason is beside it |
| Skipped | You left it out |

The app asks instead of guessing. For example, `1,299` can mean 1299 or 1.299.

## Listing profiles

A profile describes a listing form: which fields it has and what they accept. Edit profiles
under **Listing Profiles**. The ones that come with the app are starting points. To make your
own, open the closest one and choose **New from this**.

- **Fields can depend on each other.** Shoe size can be asked for shoes only.
- **Unknown dropdown values are asked once.** The app remembers your answer for that profile.
- **After changing a profile,** open your spreadsheet in the Product Library and choose
  **Check again**.

## The live workspace

The browser is on the left. On the right are your spreadsheet, with the current row marked,
and every step the agent takes. A step only turns green after a check.

| Button | What happens |
|---|---|
| Pause, Resume | The agent holds still, then goes on where it was |
| Take control | The agent stops first, then the page is yours |
| Return control to agent | It looks at the page again and repeats its step |
| Approve listing | The agent saves the listing. Before that, nothing is saved |
| Skip product | Goes on with the next one |
| Stop | Ends the session. You can continue it later |

- The coloured frame around the browser means that **the agent is in control**. Your clicks do
  not reach the page then.
- The agent only works while you can see it. On another screen of the app, it waits.
- Other programs and your own mouse stay free.

## When the agent asks you

| Question | What to do |
|---|---|
| A step could not be checked | Look at the field. Correct it yourself and choose **Leave it as it is**, or choose **Try again** |
| The page does not say whether it saved | Look in your shop's own list of products. Then answer **It was saved** or **It was not saved** |
| Did you save this product yourself? | The form is gone after you had the browser. Your answer prevents a second listing |
| What the agent entered is no longer there | The page has emptied the form. **Try again** starts this product over |
| The website cannot be reached | Check your internet connection, then choose **Try again** |
| Sign-in, security check or limit | Do what the page asks. The agent never tries to get past it |

## When something goes wrong

| What happens | What the agent does |
|---|---|
| The page crashes, freezes or loads again halfway | It starts that product over, on an empty form |
| The website or your connection is down | It tries again, then waits for you. No other product is used up |
| Two products in a row fail for a technical reason | It waits for you |
| The disk is full | The session ends. Make space, then continue |
| The app or the computer stops | At the next start, the dashboard offers to continue |

**The agent never saves a product twice to be sure.** If nobody can tell whether it was saved,
the product is marked "May be listed". Look for it in your shop. Then select it in the
**Automation History** and choose **It is there** or **It is not there**.

**To see all this safely,** choose "Practice product, invented" in the workspace. The list
beside it makes the practice form misbehave in different ways.

## After a session

The **Automation History** keeps every session, product and step.

- **Continue** lists the products that were certainly not saved.
- **Save report** writes an Excel workbook or a web page that you can print. The workbook has a
  sheet "Not listed" with the original rows. Correct them there and import that sheet.
- **See the page** shows a picture of the page at the moment of a problem.
- **Allow listing again** is for products that you have deleted in your shop.

## TikTok Shop, United States

The agent fills in the page **Add new product** of Seller Center and presses **Save as a
draft**, after your approval. It never presses "Submit for review". You look at each draft in
Seller Center and submit it yourself.

**First practise.** Import `samples/tiktok_home.xlsx` with the profile **TikTok Shop US**,
choose **List these products**, and keep the target **TikTok form, practice copy**.

**Then your own shop:**

1. **Read TikTok's rules.** They do not forbid a tool like this one, but they do not clearly
   allow it either, and TikTok can suspend a shop. Ask seller support if you are unsure. The
   links are in **Marketplace Settings**.
2. **Choose your listing form.** In Marketplace Settings, open Seller Center in the workspace
   and sign in yourself. Go to Products, Add products, Add new product. Then press **Use the
   page that is open there**.
3. **Press "Check the form" in the workspace.** The agent only looks, and lists which fields it
   can find on the real page. If something is missing, stop here.
4. **List one product.** The first session is limited to one. Check the draft in Seller Center
   before you go on.
5. **Copy the message** that TikTok shows after saving into Marketplace Settings. Until then,
   the agent asks you after every product whether it was saved.

| Column | What it must contain |
|---|---|
| Photos | 1 to 9 per product, JPG or PNG, at least 600 by 600 pixels, up to 10 MB |
| Product name | 25 to 200 characters |
| Category | Every level exactly as TikTok shows it, for example `A > B > C` |
| Brand | A brand that TikTok has authorized for you. Empty means "No brand" |
| Description, price, stock | Prices in US dollars |
| CA Prop 65 (two columns) | Yes or No. These are legal statements by you, so the agent never answers them for you |
| Package weight and size | In pounds and inches, with the packaging |

A product that was saved is not offered again, not even from a new import.

## Settings

| Setting | Our advice |
|---|---|
| Before saving a listing | Keep your approval on until you trust the results. On a real marketplace it is always on |
| When a step cannot be verified | "Wait for me" while you watch. "Set the product aside" to look at the problems later |
| Time between two products | Respect the limits of the marketplace. This is not a way around them |
| After a technical problem | The waits grow: 5, 15, then 45 seconds |

**Settings file.** Save your settings and profiles to a file, as a backup or for another
computer. You see what would change before you load one. Products, history and sign-ins are
not in it.

## Privacy

- Everything stays on your computer: products, history, pictures, logs and sign-ins.
- You sign in yourself, in the app's own browser. The app never sees or stores your password.
- There are no pictures of pages that ask for a password.
- To sign out everywhere, clear the browser data in Settings.

## Getting help

1. **Dashboard, System checks:** does everything say "Ready"?
2. **Logs and Diagnostics:** choose "Warnings and errors".
3. **Save support file** packs the last logs, your settings and facts about your computer.
   Your user name is removed. Look into it before you pass it on, because logs can mention your
   files and texts of your products. The app never sends it.

## Keyboard

| Keys | What they do |
|---|---|
| Ctrl+1 to Ctrl+9 | Open the screens in the order of the menu |
| F1 | Open this guide at the chapter for the current screen |
| Tab, Space | Move between buttons and press them |

On a Mac, use Cmd instead of Ctrl.

## What it cannot do yet

- Products with variations, such as one listing with several sizes
- Date fields that only open a calendar
- Pages in other languages than English
- Videos and size charts
- Other marketplaces than TikTok Shop US
