
# github ui


create a new project my-git-viewer in folder ".my-git-viewer" . Use ./my-redis-viewer project as a skeleton and design and copy all its features as sqlite db and migrations, preferences, .github/workflows/my-redis-viewer-build.yml . Dont' model profiles or datasources or anything else. 

Application requirements:

The idea is, for a given folder containing git repo, display several git views about branches, changes, commits, tags, remotes, etc

For now let's start with the following requirements:
 1. I have a list of folders each representing a git project in local machine. The list allow sto quickly locate a project by folder name, add a new folder with custom name and optional description, edit and delete folder/project
 2. when user enters a folder they see several "git views". For now just implement a view that list all the local branches in a table with name, creation and update ts with sorting and filters. 

Note: for now we only support local git repos, but in the future we plan to support remotes

do you have any questions or UI design suggestions or blockers before start ? 

Answers:
1. yes
2. implement the fastest one
3. yes
4. yes

UI: don't show a sidebar, no about button in screen, only in help->about menu

technical: assume git is installed locally. yes read-only for now

# branch details

when user double clicks a branch row, it enters into the branch details screen. This should be represented conceptually (app navigation) as a new level , ej:  project -> branch -> foo

the branch details screen displays the merge/rebases in a vertical tree like structure at the left, and at the right a table with commits and its details (msg, changes, date, author, etc). Maybe is a good idea to paginate the commits table 

do you have any questinos ? 

when a commit is selected and user double clicks one of the files (added, modified, deleted) there changes should be displayed in a modal as a diff viewer, do you have any questions before start ? 