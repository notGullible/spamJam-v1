package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"log"
	"os"
	"regexp"
	"mvdan.cc/xurls/v2"
)

func main(){
	files := [...]string{
		"E:\\College\\Sem-8\\Data\\Palash-Complete-SMS-Export\\messages-2026-01-11\\messages.json",
		"E:\\College\\Sem-8\\Data\\Motimom-Complete-SMS-Export\\messages.json",
	}

	outputFile, err := os.Create("E:\\College\\Sem-8\\Data\\Complete_Merged_Dataset\\removed_links-palash_motimom_combined_sms.txt")
	if err != nil {
		log.Fatalf("Error reading file: %v", err)
	}
	defer outputFile.Close()
	
	total := 0
	fetched := 0
	duplicates := 0
	avg_length := 0.0
	max_length := 0
	writter := bufio.NewWriter(outputFile)
	rx := xurls.Relaxed()


	if_exist :=  make(map[string]struct{})
	for _, file := range(files){
		inputFile, err := os.Open(file)
		if err != nil {
			log.Fatalf("Error reading file: %v", err)
		}
		defer inputFile.Close()
		
		scanner := bufio.NewScanner(inputFile)
		
		var data map[string]interface{}
		for scanner.Scan(){
			total += 1
			fmt.Fprintf(os.Stdout, "\rProgress: %3d", total)
			os.Stdout.Sync() 
			
			err = json.Unmarshal(scanner.Bytes(), &data)
			if err != nil {
				log.Fatalf("Error unmarshalling JSON: %v", err)
			}
			
			// Accessing data requires type assertions
			if body, ok := data["body"]; ok {				
				re := regexp.MustCompile(`\r?\n`)
				cleanedStr := re.ReplaceAllString(body.(string), "\\n")
				cleanedStr = rx.ReplaceAllString(cleanedStr, "[LINK]")
				
				_, ok := if_exist[cleanedStr]
				if !ok {
					fetched += 1
					avg_length += float64(len(cleanedStr))
					max_length = max(max_length, len(cleanedStr))
					writter.WriteString(fmt.Sprintf("%s\n", cleanedStr))
					if_exist[cleanedStr] = struct{}{}
				} else{
					duplicates += 1
				}
			}
			
		}
	}
		
	err = writter.Flush()
	if err != nil {
		fmt.Println(err)
	}
	
	fmt.Printf("\nTotal SMS: %d\n", total)
	fmt.Printf("Processed SMS: %d\n", fetched)
	fmt.Printf("Duplicates SMS: %d\n", duplicates)
	fmt.Printf("AVG SMS length: %.2f\n", avg_length/float64(fetched))
	fmt.Printf("Max SMS length: %d\n", max_length)
}