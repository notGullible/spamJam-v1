import csv
import re

# Regex to match URLs (http, https, www)
URL_REGEX = re.compile(
    r'(https?://\S+|www\.\S+)',
    re.IGNORECASE
)

input_file = './final_merged_dataset.csv'
output_file = './removed_links-final_merged_dataset.csv'

rows_read = 0
msgs_modified = 0

with open(input_file, newline='', encoding='utf-8') as infile, \
     open(output_file, 'w', newline='', encoding='utf-8') as outfile:

    reader = csv.DictReader(infile)
    writer = csv.DictWriter(outfile, fieldnames=reader.fieldnames)

    writer.writeheader()

    for row in reader:
        rows_read += 1

        if 'Msg' in row and row['Msg']:
            original_msg = row['Msg']
            new_msg = URL_REGEX.sub('[LINK]', original_msg)

            if new_msg != original_msg:
                msgs_modified += 1

            row['Msg'] = new_msg

        writer.writerow(row)

print(f"Rows read: {rows_read}")
print(f"Msgs modified: {msgs_modified}")
print(f"Output saved to: {output_file}")
